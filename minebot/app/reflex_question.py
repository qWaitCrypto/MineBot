"""The reflex frame question: Body facts as plain sentences, options as concrete things to do.

This is the only place that writes question text for Decision.  Check wording
changes offline against recorded frames.
The module is pure: callers hand in raw facts and get back a request body.
"""

from __future__ import annotations

from minebot.contract.sleep import sleep_clock_sentence, sleep_window

import copy
import math
import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from minebot.app import guards, posture as posture_module
from minebot.body.combat import melee_candidates, select_entity_match
from minebot.body.combat_facts import BODY_REACH, entity_distance, within_sword_reach
from minebot.body.navigation import escape_leg
from minebot.contract.archery import archery, last_shot_sentence
from minebot.brain.registry import premise_of
from minebot.contract import exposure
from minebot.app.body_control import admission
from minebot.app.life_profile import body_item, work_role
from minebot.app.world_record import death_words, dimension_id, dimension_words, portal_paths
from minebot.body import mob_facts
from minebot.body.protection import PILLAR_BLOCKS, PILLAR_HEIGHT, pillar_shortage
from minebot.body.threat_reach import DODGE_MARGIN, DODGE_STEP_REACH, dodge_paths
from minebot.body.furnace import furnace_progress, smelt_seconds_per_item
from minebot.body.food import FOOD, cooks_to, full_prevents_eating, pick_food
from minebot.contract.effects import EFFECT_DAMAGE, burning_words, effect_words, has_effect, resists_fire
from minebot.contract.messages import bag_slots_used, sample_age_s

# Options that protect the Body.  They are asked in a separate question and
# only used when Decision says the Body is in danger.
# One quick step in a direction the Body reports it can walk (Body fact
# ``steps``); a dodge goes on as Decision chooses step after step.
STEP_DIRECTIONS = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")
STEP_OPTIONS = tuple(f"step_{direction}" for direction in STEP_DIRECTIONS)
PROTECTIVE = ("put_out_fire", "step_into_water", "cushion_fall", "swim_up", "go_ashore", "dig_to_air", "engage", "ranged", "move_away",
              "shield", *STEP_OPTIONS)
# A fall of this many blocks or fewer does not hurt.
SAFE_FALL_BLOCKS = 3.0
# Best first; engageEntity draws the first one owned (MineBotClientBody.MELEE_WEAPONS).
MELEE_WEAPONS = ("netherite_sword", "diamond_sword", "iron_sword", "copper_sword", "stone_sword", "golden_sword",
                 "wooden_sword", "netherite_axe", "diamond_axe", "iron_axe", "copper_axe", "stone_axe", "golden_axe",
                 "wooden_axe")
# Armour points of each worn piece, from the game's item attributes.
ARMOUR_POINTS = {
    **{f"{material}_{piece}": points for material, row in {
        "leather": (1, 3, 2, 1), "chainmail": (2, 5, 4, 1), "iron": (2, 6, 5, 2), "golden": (2, 5, 3, 1),
        "copper": (2, 4, 3, 1), "diamond": (3, 8, 6, 3), "netherite": (3, 8, 6, 3)}.items()
       for piece, points in zip(("helmet", "chestplate", "leggings", "boots"), row)},
    "turtle_helmet": 2, "elytra": 0, "carved_pumpkin": 0,
}
# Armour toughness of each worn piece by material; other materials have none.
ARMOUR_TOUGHNESS = {"diamond": 2, "netherite": 3}
# Tell Decision when a projectile has a known effect on a target.
# Keep the attack option available.
PROJECTILE_CONSEQUENCES = {
    "enderman": ("An enderman teleports away from arrows: arrows do not hurt it, and aiming at it means looking at "
                 "endermen, which angers the ones nearby."),
}
# Mobs that keep up with a running player: fleeing does not lose them. Said
# in the move_away option as what moving away does; the program's verdict
# "The Body can deal with it" that once carried it was removed at the user's
# word.
FAST_CHASERS = frozenset({"magma_cube", "spider", "cave_spider"})
NO_WAY_SAID_S = 30.0
# move_away is one whole act: the Body runs from what can
# hurt it until nothing can within the horizon, or no way gains a second
# (RUN_ENDS). A one-step dodge chosen again every second was executed again and
# again and mostly moved the Body nowhere: most times the mob was already 16 or
# more blocks away. So a mob already that far away is not run from (nothing to
# do). A pursuer that crosses its whole arena can still be sidestepped.
# A creature hurting the Body now (hurting_now) is run from however far off it
# is: a shooter out at 25 blocks kept hitting a burning Body while no frame
# offered a way out of its fire.
FLEE_CAP = 24.0
RUN_NAMES_MAX = 4


def _wound_words(target: Mapping[str, Any]) -> str:
    """A mob's health once it is hurt, as a player sees a wounded mob: how
    far the fight has gone."""
    health, most = target.get("health"), target.get("max_health")
    if isinstance(health, (int, float)) and isinstance(most, (int, float)) and 0 < health < most:
        return f", health {health:.0f} of {most:.0f}"
    return ""


def _blocks(dist: float) -> str:
    return f"{round(float(dist), 1):g}"


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def strikers(near: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hostile mobs in sight that strike in melee and are within their reach of the Body now."""
    return [mob for mob in near if mob_facts.within_blow(mob)]


def mob_kind(target: Mapping[str, Any]) -> str:
    """A mob's kind: its type, else its name."""
    return str(target.get("type") or target.get("name") or "").lower().removeprefix("minecraft:").replace(" ", "_")


# Where a run from the mobs ends, as the run itself decides it.
RUN_ENDS = "until it is far enough away, or no better place to stand is near."
# What the Body said of a run that did not take it farther (navigation.move_away), in the words of the next run option.
RUN_SHORT_WORDS = {
    "already_out_of_reach": "the exposure check found nothing reaching the Body where it stood",
    "no_better_place": "no better place to stand is near",
    "not_farther": "it walked, but the nearest hostile was no farther off",
    "not_gaining": "the nearest hostile was no farther off after a leg while the Body lost health",
    "no_route_found": "no open ground led away from the mobs",
    "not_moved": "its legs ended with the Body where it stood",
}
# Those the Body says only when it walked nowhere.
RUN_STOOD = frozenset({"already_out_of_reach", "no_better_place", "not_moved"})
# Said where exposure, the one reading of who can reach the Body, could not be read.
EXPOSURE_UNKNOWN_WORDS = "Whether anything reaches the Body is unknown now: its exposure could not be read."
# How far the Body may stand from where runs from the mobs began and still be where they ran.
SAME_PLACE_BLOCKS = 4.0
AIR_FULL = 300
AIR_PER_SECOND = 20
# Slack between the air left and the measured way up: the Decision answer and the turn upward take time.
AIR_ROUTE_MARGIN_S = 3.0
DEFAULT_ACTION_INTENTS = {
    "put_out_fire": "Pour water at the Body's feet to put out the fire.",
    "cushion_fall": "Pour the water bucket just before landing to land in water.",
    "scoop_water": "Fill an empty bucket from a water source within reach.",
    "eat": "Eat food from the inventory.",
    "move_away": "Move away from the nearby hostile mob.",
    **{key: f"Step a few blocks {key.removeprefix('step_')}." for key in STEP_OPTIONS},
    "engage": "Fight back against the selected hostile mob.",
    "ranged": "Shoot the selected hostile mob.",
    "shield": "Raise the shield toward incoming attacks.",
    "go_home": "Walk to the home position.",
    "go_home_portal": "Walk into the portal that leads to the dimension where home is.",
    "approach_player": "Walk to the nearby player.",
    "follow_player": "Follow the nearby player.",
    "look_player": "Look toward the nearby player.",
    "seek_player": "Find the player named in the life profile.",
    "return_into": "Walk back into the scope C.",
}
# A health change smaller than this is regeneration noise, not an injury.
HURT_MARGIN = 0.4
LOW_HEALTH = 8.0
HEAVY_LOSS = 4.0
# Within this many blocks of a place the Body is at it (the task book's
# "beside the player" / "at home"): an option to go there is not offered.
AT_PLACE_BLOCKS = 2
VITAL_BASELINE_S = (3.0, 8.0)
# The same protective action started this many times within the window, and
# the Body hurt again during at least REPEAT_HURT of them, is said as a fact.
REPEAT_WINDOW_S = 90.0
# How long after a choice made under harm its effect is said, and how soon: a
# frame read in the same second shows nothing of what the choice did yet.
CHOICE_EFFECT_SAID_S = 30.0
CHOICE_EFFECT_MIN_S = 1.0
REPEAT_MIN = 3
REPEAT_HURT = 2
# The ways a creature itself hurts the Body (exposure.WAYS less the place and a fall).
CREATURE_WAYS = ("melee", "shot", "blast")
_REPEAT_WORDS = {
    "put_out_fire": ("Pouring water", "poured water"),
    "engage": ("Fighting back", "fought back"),
    "ranged": ("Shooting", "shot"),
    "move_away": ("Moving away", "moved away"),
}

# The results that end a protective streak: the mob is dead.
HELPED_REASONS = frozenset({"killed", "completed"})

_ARGS_NOT_SHOWN = {"timeout_s", "segment_timeout_s", "max_segments", "intent"}
# The Agent's own reading of where the Body is, what keeps it there and what
# would end it. Said first in every
# frame; with it the danger branch may keep the Body where it is. In a replay of a
# night in live order, protective choices inside sealed places nearly all
# went, those where protection was due stayed, and the engages that took the
# Body out of its hole turned to staying.
STAY_PUT = "Stay where the Body is now."
# Said with staying while the Body is harmed now (harm_now): staying then stops the running work.
HOLD_STOPS_WORK = " The current work stops until the harm ends; the Body's own reflexes still move it."
# Asked once a second while a protective action runs under a stance:
# whether the Agent's reading still holds. Hurt, a close mob or the target
# gone still ask the protective choice again on their own.
STANCE_CHECK = {
    "type": "choice",
    "instructions": ("Compare the facts above with the Agent's reading of the situation. "
                     "Does that reading still hold for the Body now?"),
    "criteria": {
        "holds": ("Yes: the Body is still in the situation the Agent's reading describes, "
                  "and nothing it says would end it has happened."),
        "broken": ("No: the Body has left the situation the Agent's reading describes, "
                   "or something it says would end it has happened."),
    },
}


def call_arguments(params: Mapping[str, Any] | None) -> dict[str, Any]:
    return {key: value for key, value in (params or {}).items() if key not in _ARGS_NOT_SHOWN}


def call_text(tool: str, params: Mapping[str, Any] | None = None) -> str:
    """Write a call the way the Agent would read it, without transport arguments."""
    shown = ", ".join(
        f"{key}={json.dumps(value, ensure_ascii=False)}"
        for key, value in call_arguments(params).items()
    )
    return f"{tool}({shown})"


# Keys a health sample carries for how long the Body has gone without losing health; no value of the Body.
HEALTH_MARKS = ("health_since", "health_lost_at")


def _health_marks(samples: Sequence[tuple[float, Mapping[str, Any]]]) -> dict[str, float]:
    """The marks read off samples that carry none (samples saved before the marks were kept): since the first
    health sample, and the last time health fell between two of them."""
    marks: dict[str, float] = {}
    last = None
    for stamp, values in samples:
        if "health" not in values:
            continue
        marks.setdefault("health_since", stamp)
        if last is not None and values["health"] < last - HURT_MARGIN:
            marks["health_lost_at"] = stamp
        last = values["health"]
    return marks


class VitalWindow:
    """Recent health and air samples for the whole Body, not for one call."""

    def __init__(self) -> None:
        self._samples: list[tuple[float, dict[str, float]]] = []
        # Protective actions started, each with whether the Body was hurt
        # while it was the latest one.
        self._protections: list[dict[str, Any]] = []
        # The runs from the mobs in a row that did not take the Body farther,
        # each with when it started, the Body's reason and where it ran from
        # what (run_place), all in one place against one danger. Said on the
        # next run option: in a closed hall, run after run found no route
        # while blazes burned the Body; run after
        # run stood where nothing could reach the Body and said it was away.
        self._runs_short: list[dict[str, Any]] = []
        # The latest choice carried out while the Body was being harmed
        # (harm_now), with health and air as it was made: the frames after it
        # say what it did to the harm (choice_effect_sentence).
        self._choice: dict[str, Any] | None = None

    def note_choice(self, now: float, label: str, facts: Mapping[str, Any]) -> None:
        """A choice is carried out on these facts. Made while the Body is
        harmed, it is kept for the frames after it; made on an unharmed Body,
        it ends the one kept before."""
        if not harm_now(facts):
            self._choice = None
            return
        self._choice = {"at": now, "label": label,
                        **{key: float(facts[key]) for key in ("health", "oxygen") if _number(facts.get(key))}}

    def lowest_health(self, since: float) -> float | None:
        """The lowest health sampled since this moment."""
        seen = [values["health"] for stamp, values in self._samples if stamp >= since and "health" in values]
        return min(seen) if seen else None

    def note_protection(self, now: float, choice: str, facts: Mapping[str, Any] | None = None) -> None:
        """Record that a protective action started, on these facts when given."""
        self._protections = [entry for entry in self._protections if now - entry["at"] <= REPEAT_WINDOW_S]
        entry = {"at": now, "choice": choice, "hurt": False, "failed": False,
                 "where": None if facts is None else run_place(facts)}
        if choice == "move_away" and facts and not (facts.get("stale") or facts.get("missing")):
            # Keep only identities from this actual retreat. H1 may refer to a
            # different creature on the next frame and a path is just a proposal.
            threats = entry["where"]["danger"]["threats"]
            entry["distances"] = {mob["id"]: mob["dist"] for mob in hostiles(facts)
                                  if mob.get("id") and mob["id"] in threats}
            entry["health"] = facts.get("health")
        self._protections.append(entry)

    def _follow_runs_short(self, where: Mapping[str, Any] | None) -> None:
        """Keep the streak of short runs while the Body is where its first run started, against that danger; end it
        otherwise. Measured from the first start, small moves cannot carry the streak off step by step."""
        if not self._runs_short or where is None:
            return
        if self._runs_short[0]["where"] is None:
            self._runs_short[0]["where"] = where
            return
        anchor = follow_run_place(self._runs_short[0]["where"], where)
        if anchor is None:
            self._runs_short = []
        else:
            self._runs_short[0]["where"] = anchor

    def note_protection_result(self, choice: str, success: bool, reason: str = "") -> None:
        """Record that the latest protective action of this kind reported failure.

        A failed attempt has not helped either: go_to_surface failed again and
        again with no route up and was chosen again each time, health full,
        so the hurt-only count never said it.
        """
        if choice == "move_away" and success:
            self._runs_short = []
        short = next((key for key in RUN_SHORT_WORDS if key in reason), None)
        if (choice == "move_away" and not success and short and self._protections
                and self._protections[-1]["choice"] == choice):
            latest = self._protections[-1]
            self._follow_runs_short(latest["where"])
            self._runs_short.append({"at": latest["at"], "reason": short, "where": latest["where"]})
        if self._protections and self._protections[-1]["choice"] == choice:
            # One that ended in success helped: a fight that killed its mob is
            # no repeat that "has not helped", even when the Body was hit
            # during it.
            # An arrow loosed is no mob down: shot after shot while blazes
            # burned the Body never added up to "has not helped".
            self._protections[-1]["ended"] = True
            if choice == "move_away":
                self._protections[-1]["result"] = reason
            if not success:
                self._protections[-1]["failed"] = True
                self._protections[-1]["reason"] = reason
            elif reason in HELPED_REASONS:
                self._protections[-1]["helped"] = True

    def note_protection_stopped(self, choice: str) -> None:
        """Record that Decision stopped the latest protective action of this
        kind before it could end by itself.

        Such an attempt says nothing about whether the action helps: when each
        swim up was stopped after a couple of seconds, the stops were said as
        "Swimming up has not helped: swum up 8 times", and the Body drowned
        while that sentence pushed toward handing back to the Agent.
        """
        if self._protections and self._protections[-1]["choice"] == choice:
            self._protections[-1]["stopped"] = True

    @staticmethod
    def _note_path_reached(entry: dict[str, Any], facts: Mapping[str, Any]) -> None:
        """A move away whose path (exposure_path, the cells ahead the Body walks into) a mob it ran from can reach
        by the time the Body is there: the run's way stays in that mob's reach. Kept as who and how, a fact the
        frames say beside the runs."""
        if entry["choice"] != "move_away":
            return
        threats = set(((entry.get("where") or {}).get("danger") or {}).get("threats") or ())
        found = {(source.name, source.way)
                 for _, source in path_creatures(facts) if not source.estimated and (not threats or source.id in threats)}
        if found:
            entry["path_reached"] = sorted({tuple(pair) for pair in entry.get("path_reached") or ()} | found)

    def _repeat(self, now: float) -> dict[str, Any] | None:
        """The latest protective action, started again and again while the
        Body kept being hurt.  Each move away ended normally while magma
        cubes kept reaching the Body, and it moved away again and again until
        it died."""
        streak: list[dict[str, Any]] = []
        for entry in reversed(self._protections):
            if now - entry["at"] > REPEAT_WINDOW_S or (streak and entry["choice"] != streak[0]["choice"]):
                break
            if entry.get("stopped"):
                continue  # stopped by Decision: neither helped nor failed
            if entry.get("helped"):
                break
            streak.append(entry)
        hurt = sum(1 for entry in streak if entry["hurt"])
        failed = sum(1 for entry in streak if entry.get("failed"))
        if len(streak) < REPEAT_MIN or sum(1 for entry in streak if entry["hurt"] or entry.get("failed")) < REPEAT_HURT:
            return None
        repeat = {"choice": streak[0]["choice"], "count": len(streak), "hurt": hurt, "failed": failed,
                  "age_s": now - streak[-1]["at"]}
        reached = [entry["path_reached"] for entry in streak if entry.get("path_reached")]
        if reached:
            repeat["path_reached"] = len(reached)
            repeat["path_by"] = sorted({tuple(pair) for pairs in reached for pair in pairs})
        return repeat

    def _last_attempt(self, now: float, facts: Mapping[str, Any]) -> dict[str, Any] | None:
        """A failed protection here, or a hit from the same threat during a live retreat.
        A retreat can cover ground while the attacker follows, so only the failed
        attempt needs to be in the same place."""
        entry = self._protections[-1] if self._protections else None
        if (entry is None or entry.get("stopped") or entry.get("where") is None
                or now - entry["at"] > NO_WAY_SAID_S):
            return None
        if not entry.get("failed"):
            if entry["choice"] != "move_away" or entry.get("ended") or not entry.get("hurt"):
                return None
            hit = facts.get("hurt_source")
            if not isinstance(hit, Mapping):
                return None
            age = hit.get("seconds_since_hurt", hit.get("age_s"))
            attacker = hit.get("id")
            if (attacker and _number(age) and 0 <= age <= now - entry["at"]
                    and attacker in entry["where"]["danger"]["threats"]
                    and attacker in danger_signature(facts)["threats"]):
                if not (facts.get("stale") or facts.get("missing")):
                    entry["hit_by"] = attacker
                return {"choice": "move_away", "hurt_by": attacker, "age_s": now - entry["at"]}
            return None
        here = run_place(facts)
        if (follow_run_place(entry["where"], here) is None
                or not set(here["danger"]["threats"]) & set(entry["where"]["danger"]["threats"])):
            return None
        return {"choice": entry["choice"], "reason": entry.get("reason") or "", "age_s": now - entry["at"]}

    @staticmethod
    def _separation(facts: Mapping[str, Any], near: list[dict[str, Any]],
                    distances: Mapping[str, float]) -> dict[str, Any]:
        return {"cell": _cell(facts.get("position", facts.get("pos"))),
                "distances": {m["id"]: m["dist"] for m in near if m.get("id") in distances},
                "health": facts.get("health")}

    def _retreat_effect(self, now: float, facts: Mapping[str, Any],
                        near: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Was separation from the same threat sustained after the last walk?

        An intervening step or another route probe is not a new result. Forget
        the old comparison when the threat leaves the observed neighbourhood.
        """
        if facts.get("stale") or facts.get("missing"):
            return None
        for run in reversed(self._protections):
            age = now - run["at"]
            if age > NO_WAY_SAID_S:
                break
            if run.get("helped"):
                return None
            if run["choice"] != "move_away" or run.get("stopped") or not run.get("ended"):
                continue
            if run.get("result") == "already_out_of_reach":
                return None
            where = run.get("where") or {}
            if where.get("dimension") and facts.get("dimension") and where["dimension"] != facts["dimension"]:
                return None
            distances = run.get("distances") or {}
            if not distances:
                return None
            cell = exposure.here(facts)
            if cell is not None and not any(src.acts and src.id in distances for src in cell.sources):
                # No path to the Body left in the observed horizon. Do not
                # reopen this comparison in a later encounter with the same id.
                if not any(mob.get("id") in distances for mob in near):
                    run.pop("distances", None)
                return None
            other = next((mob for mob in near if mob.get("id") in distances), None)
            if not other:
                return None
            ident = other["id"]
            before, after = distances[ident], other["dist"]
            ray = other.get("eye_to_body_clear")
            if "after_move" not in run:
                run["after_move"] = self._separation(facts, near, distances)
            first = run["after_move"]
            direct = (cell is not None and any(
                src.id == ident and src.acts and not src.estimated and src.earliest_s == 0
                and src.way in CREATURE_WAYS for src in cell.sources))
            # Track renewed exposure independently of which defence is available.
            exposed = direct and ray is not False and (ray is True or other.get("in_sight") is True)
            landed = first["distances"].get(ident)
            # "away" met the caller's damage budget at one instant. If the attacker
            # that hit us on this run has caught up, show the available counter
            # alongside another escape. An opening to chase is not a counter.
            hit = run.get("hit_by") == ident
            contact = hit and after <= before and (exposed or (
                ray is not False and other.get("in_sight") is True
                and within_sword_reach(other.get("nearest_dist")) is True))
            return {"id": ident, "age_s": round(age, 1), "from": round(before, 2), "now": round(after, 2),
                    "health": run.get("health"), "result": run.get("result") or run.get("reason"),
                    "after_cell": first["cell"], "after_health": first["health"], "after_distance": landed,
                    "line": ray, "exposed": exposed, "hit_by_it": hit, "contact_after_hit": contact,
                    "not_farther": landed is not None and landed <= before and after <= before}
        return None

    def add(self, now: float, facts: Mapping[str, Any], *, retreat_ended: bool = False) -> dict[str, Any]:
        """Record this frame and return the values from a few seconds ago."""
        sample: dict[str, Any] = {key: float(facts[key]) for key in ("health", "oxygen")
                                  if isinstance(facts.get(key), (int, float))}
        near = hostiles(facts)
        if retreat_ended and self._protections and not (facts.get("stale") or facts.get("missing")):
            entry = self._protections[-1]
            if entry.get("distances") and not entry.get("stopped") and not entry.get("ended"):
                entry["after_move"] = self._separation(facts, near, entry["distances"])
        if near and isinstance(near[0].get("id"), str) and near[0]["id"]:
            # Comes back as hostile_id_before / hostile_dist_before.
            sample["hostile_id"] = near[0]["id"]
            sample["hostile_dist"] = near[0]["dist"]
        before: dict[str, Any] = {}
        oldest, newest = VITAL_BASELINE_S[1], VITAL_BASELINE_S[0]
        for stamp, values in self._samples:
            if newest <= now - stamp <= oldest:
                before = {f"{key}_before": value for key, value in values.items() if key not in HEALTH_MARKS}
                before["vital_age_s"] = now - stamp
                break
        last_health = next((values["health"] for _, values in reversed(self._samples) if "health" in values), None)
        lost = "health" in sample and last_health is not None and sample["health"] < last_health - HURT_MARGIN
        if lost and self._protections and now - self._protections[-1]["at"] <= REPEAT_WINDOW_S:
            self._protections[-1]["hurt"] = True
        if self._protections and now - self._protections[-1]["at"] <= REPEAT_WINDOW_S:
            self._note_path_reached(self._protections[-1], facts)
        if "health" in sample:
            # When health last fell between two samples, and since when the samples have run, ride on the newest
            # sample: the samples a frame saves replay it whole.
            marks = next((values for _, values in reversed(self._samples) if "health_since" in values), None)
            if marks is None:
                marks = _health_marks(self._samples)
            sample["health_since"] = marks.get("health_since", now)
            if lost or "health_lost_at" in marks:
                sample["health_lost_at"] = now if lost else marks["health_lost_at"]
                before["health_lost_ago_s"] = now - sample["health_lost_at"]
            else:
                before["health_kept_s"] = now - sample["health_since"]
        repeat = self._repeat(now)
        if repeat:
            before["protection_repeat"] = repeat
        if effect := self._retreat_effect(now, facts, near):
            before["retreat_effect"] = effect
        last = self._last_attempt(now, facts)
        if last:
            before["protection_last"] = last
        choice = self._choice
        if choice is not None and now - choice["at"] > CHOICE_EFFECT_SAID_S:
            self._choice = choice = None
        if choice is not None and now - choice["at"] >= CHOICE_EFFECT_MIN_S:
            before["choice_effect"] = {**{key: value for key, value in choice.items() if key != "at"},
                                       "age_s": now - choice["at"]}
        self._runs_short = [run for run in self._runs_short if now - run["at"] <= REPEAT_WINDOW_S]
        # The Body stands elsewhere, or other hostiles are about: those runs say nothing of the danger now.
        self._follow_runs_short(run_place(facts))
        if self._runs_short and now - self._runs_short[-1]["at"] <= NO_WAY_SAID_S:
            before["runs_short"] = {"count": len(self._runs_short), "first_s": now - self._runs_short[0]["at"],
                                    "reasons": [run["reason"] for run in self._runs_short]}
        if sample:
            self._samples.append((now, sample))
        self._samples = [(stamp, values) for stamp, values in self._samples if now - stamp <= oldest]
        # Count distinct drops, not the number of frames reporting the same hurt.
        if "health_lost_ago_s" in before and before["health_lost_ago_s"] <= HARM_RECENT_S:
            recent = [row for stamp, row in self._samples if now - stamp <= HARM_RECENT_S and "health" in row]
            losses = {row["health_lost_at"] for row in recent
                      if "health_lost_at" in row and now - row["health_lost_at"] <= HARM_RECENT_S}
            if len(losses) > 1 or max(row["health"] for row in recent) - sample["health"] >= HEAVY_LOSS:
                before["heavy_or_repeated_damage"] = True
        if "oxygen" in sample:
            # The current uninterrupted direction of air change, rather than
            # a net change across an earlier breath followed by another dive.
            air = sample["oxygen"]
            direction = 0
            baseline = None
            for stamp, values in reversed(self._samples[:-1]):
                if "oxygen" not in values:
                    continue
                previous = values["oxygen"]
                change = (air > previous) - (air < previous)
                if change and direction and change != direction:
                    break
                if change:
                    direction = change
                baseline = (stamp, previous)
                air = previous
            before.pop("oxygen_before", None)
            if baseline is not None:
                before["oxygen_before"] = baseline[1]
                before["oxygen_age_s"] = now - baseline[0]
        return before


class AgentCallWatch:
    """What has changed since the Agent gave the call that runs now, measured frame by frame from the first frame
    of that call: health lost, and hostile creatures that came into the Body's sight. A fact for the frame."""

    def __init__(self) -> None:
        self._key: tuple[Any, float] | None = None
        self._health: float | None = None
        self._lost = 0.0
        self._seen: set[str] = set()
        self._came: list[str] = []

    def see(self, call: Mapping[str, Any] | None, facts: Mapping[str, Any], now: float) -> dict[str, Any] | None:
        """This frame's reading since the call began; None while no call of the Agent's runs."""
        started = call.get("started") if isinstance(call, Mapping) else None
        if not isinstance(started, (int, float)) or isinstance(started, bool):
            self._key = None
            return None
        health = facts.get("health")
        health = float(health) if isinstance(health, (int, float)) and not isinstance(health, bool) else None
        in_sight = {str(mob["id"]): mob["name"] for mob in hostiles(facts)
                    if mob.get("id") and mob.get("in_sight") is not False}
        key = (call.get("tool_call_id"), float(started))
        if key != self._key:
            self._key, self._health, self._lost, self._seen, self._came = key, health, 0.0, set(in_sight), []
        else:
            if health is not None and self._health is not None and health < self._health:
                self._lost += self._health - health
            self._health = health if health is not None else self._health
            for mob_id, name in in_sight.items():
                if mob_id not in self._seen:
                    self._seen.add(mob_id)
                    self._came.append(name)
        return {"age_s": round(max(0.0, now - float(started)), 1), "health_lost": round(self._lost, 1),
                "came_into_sight": list(self._came)}


def agent_call_sentence(facts: Mapping[str, Any]) -> str | None:
    """When the Agent gave the call that runs now, and what is new since: health lost, hostile creatures that came
    into sight, or nothing."""
    since = facts.get("agent_call_since")
    age = since.get("age_s") if isinstance(since, Mapping) else None
    if not isinstance(age, (int, float)) or isinstance(age, bool):
        return None
    news = []
    lost = since.get("health_lost")
    if isinstance(lost, (int, float)) and not isinstance(lost, bool) and lost > 0:
        news.append(f"the Body lost {lost:g} health")
    came = [str(name) for name in since.get("came_into_sight") or ()]
    if came:
        named = _and([f"the {name}" for name in came[:RUN_NAMES_MAX]]
                     + ([f"{len(came) - RUN_NAMES_MAX} more"] if len(came) > RUN_NAMES_MAX else []))
        news.append(f"{named} came into the Body's sight")
    said = "; ".join(news) if news else "nothing new: no health lost and no new hostile creature in sight"
    return f"The Agent gave this call {_seconds_words(age)} ago; since then: {said}."


def protection_change(stamp: float, choice: str, result: Mapping[str, Any]) -> str:
    """Keep a measured contact even if the next protective action changes the plan."""
    metrics = result.get("metrics")
    if not isinstance(metrics, Mapping):
        return ""
    contact = metrics.get("block_contact")
    if not isinstance(contact, Mapping):
        return ""
    before, after = contact.get("before"), contact.get("after")
    if not isinstance(after, Mapping) or not (pos := _cell(after.get("pos"))) or not after.get("block"):
        return ""

    def describe(cell):
        return str(cell["block"]) + (" source" if cell.get("source") is True else "")

    change = describe(after)
    if isinstance(before, Mapping) and before.get("block") and _cell(before.get("pos")) == pos:
        if describe(before) == change:
            return ""
        change = f"{describe(before)} -> {change}"
    when = datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds")
    return f"At {when}, during {choice} the Body observed {pos}: {change}."


def protection_experience(stamp: float, tool: str, params: Mapping[str, Any],
                          result: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    when = datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds")
    position = _position(facts.get("position", facts.get("pos")))
    return f"At {when}, {result_sentence(call_text(tool, params), result)} The Body ended at {position or 'an unrecorded position'}."


def path_met(facts: Mapping[str, Any]) -> list[exposure.Cell]:
    """The cells of the path the Body walks that a source can reach by the time the Body is there (exposure_path
    met, which the Body states only while it walks a path), in walking order; [] when none or stale."""
    if not exposure.fresh(facts):
        return []
    path = facts.get(exposure.PATH)
    raws = (path.get("met") or ()) if isinstance(path, Mapping) else ()
    return [cell for cell in (exposure.parse_cell(raw) for raw in raws) if cell is not None]


def path_creatures(facts: Mapping[str, Any]) -> list[tuple[exposure.Cell, exposure.Source]]:
    """A cell is reported when *one* source can intercept the walk. Other sources
    on it can be seconds behind. Compare each arrival with the Body's own."""
    return [(cell, source) for cell in path_met(facts) for source in cell.sources
            if source.way in CREATURE_WAYS and source.earliest_s is not None
            and (cell.body_at_s is None or source.earliest_s <= cell.body_at_s)]


def mob_mode_words(mob: Mapping[str, Any]) -> str | None:
    """What a creature is seen doing toward a fight: a creeper swelling, or one in attack mode."""
    if mob.get("swelling") is True:
        return "swelling to explode"
    if mob.get("aggressive") is True:
        return "in attack mode"
    return None


# Where a frame's entity read may sit.
HOSTILE_KEYS = ("nearby_hostiles", "hostiles", "nearby_entities", "entities", "entities_near")
CREEPER_MEMORY_S = 5.0


def hostiles(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Hostile mobs in the frame, nearest first, each with ``name`` and ``dist``."""
    found: list[dict[str, Any]] = []
    for key in HOSTILE_KEYS:
        items = facts.get(key)
        if isinstance(items, Mapping):
            items = items.get("entities", items.get("items"))
        if not isinstance(items, (list, tuple)):
            continue
        for item in items:
            # A boss, or a creature seen in attack mode, counts with the
            # hostile ones.
            # A creature that just damaged the Body is an attacker even when
            # its ordinary classification is neutral (e.g. a piglin before its
            # aggression flag is refreshed). The damage event is direct evidence
            # of hostility for this frame, not a species-specific exception.
            source = _hurt_source(facts)
            source_id = source.get("id") if source is not None else None
            if not isinstance(item, Mapping) or (item.get("hostile") is not True
                                                   and not (source_id and item.get("id", item.get("uuid")) == source_id)):
                continue
            # Native entities can remain visible during their death animation.
            # Observed zero health is a terminal game fact, not a live target
            # or a judgement about whether the Agent's intention is complete.
            health = item.get("health")
            if isinstance(health, (int, float)) and health <= 0:
                continue
            # The nearest part, not the centre: a dragon's body is many blocks long.
            dist = item.get("nearest_dist", item.get("dist", item.get("distance")))
            if dist is None and isinstance(item.get("dist2"), (int, float)):
                dist = float(item["dist2"]) ** 0.5
            if not isinstance(dist, (int, float)):
                continue
            found.append({
                "id": item.get("id", item.get("uuid")),
                "name": str(item.get("name") or item.get("type") or "hostile mob"),
                "type": str(item.get("type") or "").removeprefix("minecraft:"),
                "dist": float(dist),
                "pos": item.get("pos", item.get("position")),
                **({"swelling": item["swelling"]} if isinstance(item.get("swelling"), bool) else {}),
                **({"health": float(health), "max_health": float(item["max_health"])}
                   if isinstance(health, (int, float)) and isinstance(item.get("max_health"), (int, float)) else {}),
                **{key: item[key] for key in SEEN_KEYS if item.get(key) is not None},
            })
        if found:
            break
    return sorted(found, key=lambda entry: entry["dist"])


def seen_target(arguments: Mapping[str, Any], facts: Mapping[str, Any]) -> list[float] | None:
    """Bind a hostile by ID, or the nearest matching kind or name, unless the call already names a place."""
    kind = arguments.get("target")
    if not isinstance(kind, str) or arguments.get("near") is not None:
        return None
    kind = kind.strip().lower().removeprefix("minecraft:")
    for mob in hostiles(facts):
        pos = mob.get("pos")
        if not kind or kind not in {"nearest_hostile", mob["type"], mob["name"].lower(), str(mob["id"] or "").lower()}:
            continue
        if isinstance(pos, (list, tuple)) and len(pos) == 3 and all(isinstance(v, (int, float)) for v in pos):
            return [float(v) for v in pos]
        return None
    return None


# What the Body sees of each creature, the same for every kind. The mob's own target is not seen.
SEEN_KEYS = ("health", "max_health", "riding", "fuse_ticks", "fuse_left_ticks", "fuse", "closing_speed", "velocity", "approaching", "facing_body", "charging_shot", "recent_attacker", "boss", "aggressive",
             "angry_elsewhere", "phase_id", "head_pos", "in_sight", "strikes_for", "moves_at",
             "strikes_within", "melee_contact", "strike_every_s", "shoots", "blast", "area_within", "flies", "arena_wide_pursuit",
             "weak_part", "projectiles_glance", "crystals_heal", "pushes_within", "blast_damage",
             "body_blow", "blow_by_item", "knocks_back", "dist2", "nearest_dist", "eye_to_body_clear")
# EnderDragonPhase ids, said as a player sees them.
DRAGON_PHASES = {
    0: "circling high over the island",
    1: "swooping down to shoot a fireball",
    2: "flying in to land on the exit portal",
    3: "landing on the exit portal",
    4: "taking off from the exit portal",
    5: "perched on the exit portal, breathing fire",
    6: "perched on the exit portal, looking around",
    7: "perched on the exit portal, roaring",
    8: "charging",
    9: "dying",
    10: "hovering",
}


# A creature that closes in is said with its pace. Said only as where it was
# ("Zombie, 9 blocks away"), a mob walking toward the Body from behind blocks
# read as far off, and the Body was struck within seconds. The pace is what the
# Body measures (velocity): a number, no verdict.
CLOSING_MIN_SPEED = 0.5


def riding_words(ride: Mapping[str, Any], others: dict[str, str] | None = None, label: str = "") -> str:
    carrier = ride.get("id")
    if others is not None and isinstance(carrier, str) and carrier:
        if carrier in others:
            return f"riding the same mount as {others[carrier]}"
        others[carrier] = label
    name = str(ride.get("type") or "mount").removeprefix("minecraft:").replace("_", " ")
    speed = ride.get("speed")
    return f"riding {name}" + (f" moving at {_blocks(speed)} blocks/s" if _number(speed) and speed > 0 else "")


def closing_words(speed: float) -> str:
    return f"coming closer at about {_blocks(speed)} blocks a second"


def _blow_words(mob: Mapping[str, Any], facts: Mapping[str, Any]) -> str | None:
    """Use the same melee draw as combat choices, without claiming it is already held."""
    said = []
    hand = _main_hand(facts)
    weapon = ready_melee_weapon(facts)
    draw = mob_facts.blow_with_item(mob, weapon) if weapon and weapon != hand else None
    if draw and mob_facts.blows_to_kill({"body_blow": draw}) is not None:
        mob = {"body_blow": draw, "knocks_back": mob.get("knocks_back")}
        hand = weapon
        held = f"after drawing the {weapon}"
    else:
        held = f"with the {hand} in hand" if hand and hand != "nothing" else "with bare hands"
    blows, seconds = mob_facts.blows_to_kill(mob), mob_facts.kill_s(mob)
    if blows is not None:
        words = f"{blows} blow{'s' if blows != 1 else ''} {held} kill it" + (
            f", at the soonest {seconds:.1f} s" if seconds is not None else "")
        breaks, bare = mob_facts.weapon_breaks_after(mob), mob_facts.bare_hand_hurt(mob)
        if breaks is not None and blows > breaks:
            words += (f"; the {hand} breaks after blow {breaks}, and the blows after that are bare-handed"
                      + (f" (each takes {bare:.1f} health)" if bare is not None else ""))
        said.append(words)
    knock = mob.get("knocks_back")
    if isinstance(knock, (int, float)) and not isinstance(knock, bool) and knock > 0:
        said.append(f"one of its hits knocks the Body back about {knock:g} blocks")
    return "; ".join(said) or None


def _ways_through(facts: Mapping[str, Any]) -> set[str] | None:
    """Creatures with a verified way to reach the Body. Estimates remain possible in _unwalked."""
    cell = exposure.here(facts)
    return None if cell is None else {source.id for source in cell.sources
                                      if source.id and source.acts and not source.estimated}


def _unwalked(facts: Mapping[str, Any]) -> set[str]:
    """Distance, an unfinished walk or an unchecked firing line leaves access unresolved."""
    cell = exposure.here(facts)
    return set() if cell is None else {source.id for source in cell.sources
                                       if source.id and source.acts and source.estimated}


def _walked(mob: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    """Whether the creature stands where the Body's walks of creatures look (exposure.RADIUS each way)."""
    pos, body = mob.get("pos"), facts.get("position")
    if not (isinstance(pos, (list, tuple)) and isinstance(body, (list, tuple)) and len(pos) == len(body) == 3):
        return False
    return all(abs(float(a) - float(b)) <= exposure.RADIUS for a, b in zip(pos, body))


def phase_words(mob: Mapping[str, Any]) -> str | None:
    """Describe the observed phase without forecasting the next one."""
    return DRAGON_PHASES.get(mob.get("phase_id"))


def _seen_words(mob: Mapping[str, Any], facts: Mapping[str, Any], ways: set[str] | None = None) -> str | None:
    """One creature as observed: health, what it does, its head, how it moves, and the game's rules between it and
    the Body."""
    if not any(key in mob for key in ("velocity", "phase_id", "max_health", "riding")):
        return None
    parts = [mob["name"] + (" (a boss)" if mob.get("boss") is True else "")]
    health, most = mob.get("health"), mob.get("max_health")
    if isinstance(health, (int, float)) and isinstance(most, (int, float)):
        parts.append(f"health {health:.0f} of {most:.0f}")
    if phase := phase_words(mob):
        parts.append(phase)
    mode = mob_mode_words(mob)
    if mode:
        parts.append(mode)
    head = _position(mob.get("head_pos"))
    if head:
        away = player_distance({"pos": mob.get("head_pos")}, facts)
        parts.append(f"its head is at {head}" + (f", {away:.0f} blocks from the Body" if away is not None else ""))
    parts.append(f"{mob['dist']:.0f} blocks away")
    here, there = facts.get("position"), mob.get("pos")
    if not head and all(isinstance(pos, (list, tuple)) and len(pos) == 3 and _number(pos[1]) for pos in (here, there)):
        rise = there[1] - here[1]
        if abs(rise) >= 1:
            parts.append(f"{abs(rise):.1f} blocks {'above' if rise > 0 else 'below'} the Body")
    if mob.get("in_sight") is False:
        # Exposure traces incoming harm. It says nothing about a walk to the mob.
        around = ways is not None and str(mob.get("id") or "") in ways
        parts.append("out of the Body's sight: blocks stand between them" + (", attack path from mob to Body" if around else ""))
    if isinstance(mob.get("riding"), Mapping):
        parts.append(riding_words(mob["riding"]))
    velocity = mob.get("velocity")
    if isinstance(velocity, (list, tuple)) and len(velocity) == 3:
        speed = sum(float(v) ** 2 for v in velocity) ** 0.5
        # Movement projected toward the Body can be much less than total speed.
        toward = mob.get("closing_speed") if _number(mob.get("closing_speed")) else speed
        if mob.get("approaching") is True and toward >= CLOSING_MIN_SPEED:
            parts.append(closing_words(toward))
        elif mob.get("approaching") is True:
            parts.append(f"moving toward the Body at {toward:.0f} blocks a second")
        elif speed >= 0.5:
            parts.append(f"moving at {speed:.0f} blocks a second, not toward the Body")
        else:
            parts.append("not moving")
    if mob.get("facing_body") is True:
        parts.append("facing the Body")
    rules = _blow_words(mob, facts)
    if rules:
        parts.append(rules)
    return parts[0] + ": " + "; ".join(parts[1:]) + "."


def _bears_on_step(mob: Mapping[str, Any], facts: Mapping[str, Any], ways: set[str] | None,
                   unwalked: set[str], hit_by: Any) -> bool:
    """Whether a fact ties the creature to this step: it just hit the Body, the Body sees it, it comes toward
    the Body, or the Body's walk of it finds a way to the Body or could not rule one out (unwalked; or no
    reading of the walks while it stands where they look)."""
    if (hit_by and mob.get("id") == hit_by) or mob.get("in_sight") is not False or mob.get("approaching") is True:
        return True
    if ways is None:
        return _walked(mob, facts)
    return str(mob.get("id") or "") in ways | unwalked


def _run_mobs(near: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The observed participants within the move-away action's real horizon."""
    return [mob for mob in near if mob["dist"] <= FLEE_CAP]


def danger_signature(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Which danger the Body is in: the participants in the actual run horizon and every creature exposure says can
    reach the Body within its horizon, with the ways exposure says they reach it where it stands."""
    cell = exposure.here(facts)
    reaching = [] if cell is None else [source for source in cell.reaching() if source.way != "place"]
    # Use the run's mechanics horizon once, rather than the prose renderer's
    # old name cutoff.  Exposure sources are added independently.
    threats = {str(mob.get("id") or mob.get("type") or mob["name"]) for mob in _run_mobs(hostiles(facts))}
    threats.update(source.id or source.name for source in reaching)
    reach = None if cell is None else sorted({f"{source.id or source.name}:{source.way}" for source in reaching})
    return {"threats": sorted(threats), "reach": reach}


def follow_danger(was: Mapping[str, Any], now: Mapping[str, Any]) -> dict[str, Any] | None:
    """The danger a streak began in, carried to this reading; None when this is another danger: a threat the streak
    did not begin with (a mob come within the horizon, or one that took the place of the one run from), or a reach
    exposure states that differs from the last one it stated. A threat missing from the sample for a while, a mob
    beyond the horizon or an unknown reach is no evidence either way, and the streak keeps its last known reach."""
    if not set(now["threats"]) <= set(was["threats"]):
        return None
    if now["reach"] is not None and was["reach"] is not None and now["reach"] != was["reach"]:
        return None
    return {"threats": list(was["threats"]), "reach": was["reach"] if now["reach"] is None else now["reach"]}


def run_place(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Where a run from the mobs starts and from what: the Body's place, its dimension and its danger."""
    point = _point(facts.get("position", facts.get("pos")))
    return {"position": None if point is None else list(point), "dimension": facts.get("dimension"),
            "danger": danger_signature(facts)}


def follow_run_place(was: Mapping[str, Any], now: Mapping[str, Any]) -> dict[str, Any] | None:
    """Where a streak of runs began, carried to this reading; None when the Body is in another dimension, more than
    SAME_PLACE_BLOCKS from where the streak began, or against another danger (follow_danger). An unread place or
    dimension is no change."""
    if was["dimension"] and now["dimension"] and was["dimension"] != now["dimension"]:
        return None
    if was["position"] and now["position"] and math.dist(was["position"], now["position"]) > SAME_PLACE_BLOCKS:
        return None
    danger = follow_danger(was["danger"], now["danger"])
    return None if danger is None else {"position": was["position"] or now["position"],
                                        "dimension": was["dimension"] or now["dimension"], "danger": danger}


def in_reach_by_sample(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The hostiles the entity sample puts where they can hurt the Body now: within their blow's reach, or in sight
    within the reach of their shot, blast or area attack (mob_facts.reach). Read where exposure is unknown."""
    return [mob for mob in hostiles(facts) if mob_facts.within_blow(mob)
            or (mob.get("in_sight") is not False and mob["dist"] <= mob_facts.reach(mob))]


def no_way_through(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The hostiles out of the Body's sight whose walk to the Body finds no way through (exposure), nearest first;
    the one that just hit the Body is never among them."""
    source = _hurt_source(facts)
    hit_by = source.get("id") if source else None
    ways = _ways_through(facts)
    if ways is None:
        return []
    shut_out = ways | _unwalked(facts)
    return [mob for mob in hostiles(facts) if mob.get("in_sight") is False and _walked(mob, facts)
            and str(mob.get("id") or "") not in shut_out and not (hit_by and mob.get("id") == hit_by)]


def runs_short_sentence(facts: Mapping[str, Any]) -> str:
    """The runs in a row that did not take the Body farther, with the Body's reason for the latest; empty when none."""
    runs = facts.get("runs_short")
    if not isinstance(runs, Mapping) or not runs.get("reasons"):
        return ""
    reasons = list(runs["reasons"])
    stood = all(reason in RUN_STOOD for reason in reasons)
    did = "did not move the Body" if stood else "did not take the Body farther"
    count, first_s = len(reasons), float(runs.get("first_s") or 0.0)
    which = (f"The last run, started {first_s:.0f} seconds ago," if count == 1
             else f"The last {count} runs, the first started {first_s:.0f} seconds ago,")
    return f" {which} {did}: {RUN_SHORT_WORDS[reasons[-1]]}."


def seen_sentence(facts: Mapping[str, Any], limit: int = 3) -> str | None:
    """The mobs the Body sees, said first: the one that just hit it, then those
    in its sight, nearest first, and only then those behind blocks.

    Nearest first alone, wither skeletons in other fortress corridors, out of
    sight, filled every frame while blazes in the open shot the Body from
    farther off; the frames named no blaze until one was a few blocks away
    and the Body at low health, and it died.

    Those out of sight that the Body's walk of them finds no way to it from are
    folded into one count (one beyond the walks' reach stays a creature out of sight): one by one, wither skeletons in other corridors
    filled the frame while the Body stood sealed in.

    Only creatures a fact ties to this step are described (_bears_on_step); the rest join the count of those
    not described. Out of sight, not coming and beyond the walks, far mobs described one by one filled most
    of the threat words of every frame while no fact tied them to the step."""
    near = hostiles(facts)
    source = _hurt_source(facts)
    hit_by = source.get("id") if source else None
    ways = _ways_through(facts)
    unwalked = _unwalked(facts)
    shut = no_way_through(facts)
    ordered = sorted((mob for mob in near if mob not in shut), key=lambda mob: (
        0 if hit_by and mob.get("id") == hit_by else 1 if mob.get("in_sight") is not False else 2, mob["dist"]))
    bearing = [mob for mob in ordered if _bears_on_step(mob, facts, ways, unwalked, hit_by)]
    said = [words for words in (_seen_words(mob, facts, ways) for mob in bearing[:limit]) if words]
    rest = bearing[limit:] + [mob for mob in ordered if mob not in bearing]
    if rest and (said or len(bearing) < len(ordered)):
        unseen = all(mob.get("in_sight") is False for mob in rest)
        said.append(f"{len(rest)}{' more' if said else ''} hostile mob{'s' if len(rest) > 1 else ''} within "
                    f"{max(mob['dist'] for mob in rest):.0f} blocks"
                    + (", all out of the Body's sight." if unseen else "."))
    if shut:
        said.append(f"Behind blocks with no way through: {len(shut)} hostile{'s' if len(shut) > 1 else ''}, "
                    f"nearest {shut[0]['name']} at {shut[0]['dist']:.0f} blocks.")
    if not said:
        return None
    return "What the Body sees: " + " ".join(said)


def update_creeper_memory(
    facts: Mapping[str, Any], memory: dict[str, dict[str, Any]], now: float | None = None,
) -> list[dict[str, Any]]:
    """Keep observed creepers as bounded, time-stamped frame facts.

    The five-second window describes what was observed recently. It does not
    decide whether the Body should act; Decision still sees the sentence and
    chooses among its options.
    """
    stamp = time.monotonic() if now is None else float(now)
    current_ids: set[str] = set()
    for mob in hostiles(facts):
        if mob.get("type") != "creeper" or not mob.get("id"):
            continue
        entity_id = str(mob["id"])
        current_ids.add(entity_id)
        entry = memory.setdefault(entity_id, {})
        entry.update({
            "id": entity_id,
            "name": mob.get("name") or "creeper",
            "last_seen_position": mob.get("pos"),
            "last_seen_distance": mob.get("dist"),
            "last_seen_at": stamp,
        })
        if isinstance(mob.get("swelling"), bool):
            entry["swelling"] = mob["swelling"]
    for entity_id in list(memory):
        if stamp - float(memory[entity_id].get("last_seen_at", stamp)) > CREEPER_MEMORY_S:
            del memory[entity_id]
    result: list[dict[str, Any]] = []
    for entry in memory.values():
        age = max(0.0, stamp - float(entry.get("last_seen_at", stamp)))
        result.append({
            key: value for key, value in {
                "id": entry.get("id"),
                "name": entry.get("name") or "creeper",
                "last_seen_position": entry.get("last_seen_position"),
                "last_seen_distance": entry.get("last_seen_distance"),
                "seconds_since_seen": round(age, 3),
                "in_view": entry.get("id") in current_ids,
                "swelling": entry.get("swelling"),
            }.items() if value is not None
        })
    return sorted(result, key=lambda item: str(item.get("id", "")))


# Two last_shot readings belong to one arrow when their release times are this close.
SHOT_SAME_RELEASE_S = 0.5
# Targets kept in the shot record; the oldest are dropped first.
SHOT_RECORD_TARGETS = 32


def blocked_line(details: Mapping[str, Any]) -> str:
    """Observed geometry at one attempt. A firing position is no proof of a safe path."""
    obstacle, clear = _cell(details.get("shot_blocked_at")), _cell(details.get("clear_shot_from"))
    inside = details.get("shot_starts_in_target")
    if not obstacle and not clear and not inside:
        return ""
    origin = _cell(details.get("pos"))
    text = ("The arrow would start inside or on the target and miss" if inside else
            "Arrow path" + (f" from {origin}" if origin else "") + " blocked")
    if obstacle:
        text += f" at {obstacle}"
    if clear:
        text += f". Clear then from {clear}. Path and exposure unchecked"
    return text + "."


def record_shot_line(record: dict[str, dict[str, Any]], result: Mapping[str, Any]) -> None:
    """A blocked attempt can precede the first arrow. Never log it as a release."""
    details = result.get("metrics")
    if not isinstance(details, Mapping) or not (ident := details.get("target_id")):
        return
    ident = str(ident)
    if result.get("reason") == "arrow_released" or result.get("success") is True:
        if entry := record.get(ident):
            entry.pop("blocked_line", None)
    elif result.get("reason") == "no_clear_shot":
        entry = record.pop(ident, None) or {"target_id": ident, "shots": 0, "hits": 0}
        entry["blocked_line"] = blocked_line(details)
        record[ident] = entry
        while len(record) > SHOT_RECORD_TARGETS:
            del record[next(iter(record))]


def update_shot_record(facts: Mapping[str, Any], record: dict[str, dict[str, Any]],
                       now: float | None = None, log: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Count the arrows the Body has loosed at each target, from last_shot.

    last_shot names only the latest arrow; this keeps how many were shot at
    one target and what its health was at the first, so the shooting option
    can say it. Shots are real and outlive a death; the record does not judge
    whether to shoot.

    With ``log``, each new arrow is also appended there (release time on the
    same clock as ``now``, target, hit) so the Body loop can say who shot it.
    """
    stamp = time.monotonic() if now is None else float(now)
    latest = facts.get("last_shot")
    prior = latest.get("previous") if isinstance(latest, Mapping) else None
    for shot in (prior, latest):
        if not isinstance(shot, Mapping) or not shot.get("target_id") or not isinstance(shot.get("age_s"), (int, float)):
            continue
        target_id = str(shot["target_id"])
        released = stamp - float(shot["age_s"])
        entry = record.pop(target_id, None) or {"target_id": target_id, "shots": 0, "hits": 0}
        record[target_id] = entry  # most recent last
        entry["target_type"] = str(shot.get("target_type") or entry.get("target_type") or "")
        # age_s uses game ticks, while stamp uses wall time. Re-reading a
        # cached shot during a lag spike used to create dozens of phantom hits.
        # Keep the actual arrow until its later impact, even across a newer shot.
        ident = shot.get("shot_id")
        if isinstance(ident, str) and ident:
            recent = entry.setdefault("releases", {})
            arrow = recent.setdefault(ident, {})
            if len(recent) > SHOT_RECORD_TARGETS:
                del recent[next(iter(recent))]
        else:
            # Older client recordings only have the clock estimate.
            last = entry.get("released_at")
            if not isinstance(last, (int, float)) or abs(released - last) > SHOT_SAME_RELEASE_S:
                entry["legacy"] = {}
                entry["released_at"] = released
            arrow = entry.setdefault("legacy", {})
        if not arrow:
            entry["shots"] += 1
            if entry["shots"] == 1 and isinstance(shot.get("health_before"), (int, float)):
                entry["health_at_first_shot"] = float(shot["health_before"])
            arrow.update(released=released, target_id=target_id, target_type=entry["target_type"], hit=False)
            if log is not None:
                log.append(arrow)
            entry["unconfirmed"] = entry.get("unconfirmed", 0) + 1
        if shot.get("outcome") in ("hit", "killed", "missed") and not arrow.get("settled"):
            arrow["settled"] = True
            entry["unconfirmed"] -= 1
            if shot["outcome"] != "missed":
                entry["hits"] += 1
                arrow["hit"] = True
        while len(record) > SHOT_RECORD_TARGETS:
            del record[next(iter(record))]
    return [{key: value for key, value in entry.items() if key in (
        "target_id", "target_type", "shots", "hits", "health_at_first_shot")
             or (key in {"unconfirmed", "blocked_line"} and value)} for entry in record.values()]


def crystals_seen(facts: Mapping[str, Any]) -> int:
    """End crystals in the Body's entity read (64 blocks round it, and farther as far as the client holds them).

    Both attack options include the current crystal count so Decision can assess their effect.
    """
    seen = set()
    for key in ("entities", "nearby_entities", "entities_near"):
        items = facts.get(key) or []
        if isinstance(items, Mapping):
            items = items.get("entities", items.get("items", []))
        for entity in items if isinstance(items, (list, tuple)) else []:
            if isinstance(entity, Mapping) and str(entity.get("type") or "").removeprefix("minecraft:") == "end_crystal":
                seen.add(str(entity.get("id") or entity.get("uuid") or id(entity)))
    return len(seen)


def crystals_heal_sentence(facts: Mapping[str, Any]) -> str:
    """The end crystals still standing and what they do to the dragon, or ""."""
    crystals = crystals_seen(facts)
    if crystals == 1:
        return " 1 end crystal still stands; while it stands, it heals the dragon back to full."
    if crystals:
        return (f" {crystals} end crystals still stand; while any stands, they heal the dragon"
                " back to full.")
    return ""


def shot_record_sentence(facts: Mapping[str, Any], target: Mapping[str, Any]) -> str | None:
    """The arrows already shot at this target and its health then and now."""
    entries = facts.get("shot_record")
    if not isinstance(entries, (list, tuple)) or not target.get("id"):
        return None
    entry = next((item for item in entries if isinstance(item, Mapping)
                  and item.get("target_id") == target.get("id")), None)
    if entry is None:
        return None
    blocked = entry.get("blocked_line")
    if not entry.get("shots"):
        return blocked or None
    shots, hits = int(entry["shots"]), int(entry.get("hits") or 0)
    sentence = f"Arrows already shot at this {target['name']}: {shots}, {hits} of them hit"
    if entry.get("unconfirmed"):
        sentence += f", {entry['unconfirmed']} still unconfirmed"
    health, most = target.get("health"), target.get("max_health")
    first = entry.get("health_at_first_shot")
    if isinstance(health, (int, float)) and isinstance(first, (int, float)):
        of = f" of {most:.0f}" if isinstance(most, (int, float)) else ""
        sentence += f"; its health is {health:.0f}{of} now and was {first:.0f} at the first shot"
    return sentence + "." + (f" {blocked}" if blocked else "")


def just_hurt(facts: Mapping[str, Any]) -> bool:
    health, before = facts.get("health"), facts.get("health_before")
    return (isinstance(health, (int, float)) and isinstance(before, (int, float))
            and health < before - HURT_MARGIN)


def _ago(facts: Mapping[str, Any], key: str = "vital_age_s") -> str:
    age = facts.get(key, facts.get("vital_age_s"))
    if not isinstance(age, (int, float)):
        return "a few seconds"
    rounded = round(age)
    return f"{rounded} second" + ("" if rounded == 1 else "s")


def _hurt_source(facts: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The client's last damage source, only while the Body was just hurt:
    the client keeps it until respawn, and an old hit is not a fact about now."""
    value = facts.get("hurt_source")
    return value if isinstance(value, Mapping) and just_hurt(facts) else None


def hit_details(source: Mapping[str, Any]) -> str:
    """Only name a projectile and damage kind reported by the damage packet."""
    direct = str(source.get("direct_type") or "").removeprefix("minecraft:").replace("_", " ")
    kind = str(source.get("damage_type") or "").removeprefix("minecraft:")
    via = f" via {direct}" if direct else ""
    return via + (f" ({kind})" if kind and kind.replace("_", " ") != direct else "")


def _hurt_source_sentence(facts: Mapping[str, Any]) -> str | None:
    source = _hurt_source(facts)
    if source is None:
        return None
    name = source.get("name") or source.get("type")
    distance = source.get("distance", source.get("dist"))
    age = source.get("seconds_since_hurt", source.get("age_s"))
    ago = f"{round(age)} second" + ("" if round(age) == 1 else "s") + " ago" if isinstance(age, (int, float)) else "recently"
    if not name:
        # Poison's ticks are magic damage with no attacker: said as the poison,
        # not as something unseen that hit the Body.
        effect = EFFECT_DAMAGE.get(str(source.get("damage_type") or "").removeprefix("minecraft:"))
        if effect and has_effect(facts.get("effects"), effect):
            return f"The {effect} took health from the Body {ago}."
        # A hurt seen without the thing that did it: no name to put a "The" on.
        return f"Something the Body did not see hit it {ago}."
    where = f" at {round(distance)} blocks" if isinstance(distance, (int, float)) else ""
    return f"The {name}{where} hit the Body {ago}{hit_details(source)}."


# The same neighbourhood as nearest_hostile. Arena-wide pursuit is reported separately.
MELEE_OFFER = 16.0


def melee_order(facts: Mapping[str, Any]) -> str | None:
    posture = facts.get("posture")
    if isinstance(posture, Mapping) and posture.get("melee_order") in posture_module.MELEE_ORDERS:
        return posture["melee_order"]
    return posture_module.current(facts.get("life_profile")).get("melee_order")


def keeping_away_fails(facts: Mapping[str, Any]) -> bool:
    """The facts say keeping away from this danger is not open or is not working: no farther cell can be reached
    (the escape fact gives a reason), the same attacker hit during this retreat or the latest retreat failed (protection_last), or the
    Body was hurt or the act failed over a streak of moves away (protection_repeat), or it failed to separate
    from the same mob and is directly exposed to it again, or the attacker that hit it during the
    retreat is back in contact (retreat_effect)."""
    escape = facts.get("escape")
    if isinstance(escape, Mapping) and escape.get("reason"):
        return True
    last = facts.get("protection_last")
    if isinstance(last, Mapping) and last.get("choice") == "move_away":
        return True
    effect = facts.get("retreat_effect")
    if isinstance(effect, Mapping) and (effect.get("contact_after_hit") or (
            effect.get("result") != "away" and effect.get("exposed") and effect.get("not_farther"))):
        return True
    repeat = facts.get("protection_repeat")
    return (isinstance(repeat, Mapping) and repeat.get("choice") == "move_away"
            and bool(repeat.get("hurt") or repeat.get("failed")))


def can_borrow_walk(tool: str, rule: Mapping[str, Any] | None = None) -> bool:
    """Only hands can take a short stretch of an interrupted walk. Respect a rule's place."""
    return tool in {"consume_item", "ranged_attack", "raise_shield"} and not (rule or {}).get("where")


WALK_TOOLS = frozenset({"move_away", "__reflex_step", "move_to", "explore_for"})


def live_walk(tool: str, execution: Mapping[str, Any]) -> str | None:
    """The native walk a hand action can inherit, with or without an encounter."""
    return _live_action(execution) if tool in WALK_TOOLS else None


def step_owner(tool: str, execution: Mapping[str, Any]) -> str | None:
    """Only a moving objective or mobile hands can accept a temporary change of footwork."""
    if (tool not in {"move_away", "move_to", "explore_for", "engage_entity"} and not can_borrow_walk(tool)
            or (execution.get("facts") or {}).get("finishing")):
        return None
    return _live_action(execution)


def _live_action(execution: Mapping[str, Any]) -> str | None:
    facts = execution.get("facts") or {}
    owner = execution.get("action_id")
    if (not owner or execution.get("state") != "running" or facts.get("missing") or facts.get("stale")
            or ((facts.get("active_action_known") or facts.get("active_action_id"))
                and facts.get("active_action_id") != owner)):
        return None
    return owner


def retreat_counter(facts: Mapping[str, Any], target: Mapping[str, Any] | None) -> bool:
    return bool(target and meet_threats(facts) == "keep_away"
                and within_sword_reach(target.get("nearest_dist", target.get("dist"))) is True)


def meet_threats(facts: Mapping[str, Any]) -> str | None:
    """How the Agent's posture has the Body's own reflex meet what can reach it: defend, keep_away or fight."""
    posture = facts.get("posture")
    if isinstance(posture, Mapping) and posture.get("meet_threats") in posture_module.MEET_THREATS:
        return posture["meet_threats"]
    return posture_module.current(facts.get("life_profile")).get("meet_threats")


def melee_target(near: list[dict[str, Any]], facts: Mapping[str, Any], *,
                 selector: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """An explicit nearest_hostile selector uses its search window, without a last-attacker override."""
    order = (selector or {}).get("melee_order") or melee_order(facts)
    if selector is None and order == "creeper_last":
        source = _hurt_source(facts)
        if source and source.get("id"):
            hit_by = next((mob for mob in near if mob.get("id") == source["id"]), None)
            if hit_by is not None:
                return hit_by
    reachable = [mob for mob in near if mob["dist"] <= MELEE_OFFER
                 or (selector is None and mob.get("arena_wide_pursuit"))]
    candidates = melee_candidates(reachable, order)
    return candidates[0] if candidates else None


def durability(facts: Mapping[str, Any], item: str) -> tuple[int, int] | None:
    """Wear cannot distinguish two copies of the same item."""
    matches = [w for w in facts.get("tool_wear") or () if isinstance(w, Mapping) and item
               and str(w.get("item")).removeprefix("minecraft:") == item]
    if len(matches) == 1:
        left, maximum = matches[0].get("left"), matches[0].get("max")
        if type(left) is int and type(maximum) is int and 0 <= left <= maximum and maximum > 0:
            return left, maximum
    return None


def holds_shield(facts: Mapping[str, Any]) -> bool:
    return str(facts.get("offhand_item") or "").removeprefix("minecraft:") == "shield"


def can_ready_shield(facts: Mapping[str, Any]) -> bool:
    """The fight may use a carried shield without displacing an off-hand item."""
    if facts.get("offhand_item") not in ("", "air", "minecraft:air"):
        return False
    usable = facts.get("inventory_usable")
    bag = usable if isinstance(usable, Mapping) else _inventory(facts)
    return bool(bag and (bag.get("shield") or bag.get("minecraft:shield")))


# The fight takes on every hostile in sight within this many blocks, one after another (MineBotClientBody.FIGHT_RADIUS).
FIGHT_RADIUS = 10.0


def ready_melee_weapon(facts: Mapping[str, Any]) -> str | None:
    """The client includes positive-damage hotbar tools and excludes blocked swaps."""
    if "usable_melee_weapon" in facts:
        name = facts["usable_melee_weapon"]
        return name.removeprefix("minecraft:") if isinstance(name, str) and name else None
    # Older snapshots do not identify hotbar fallback candidates.
    source = facts.get("inventory_usable") if isinstance(facts.get("inventory_usable"), Mapping) else _inventory(facts)
    held = {str(item).removeprefix("minecraft:"): count for item, count in (source or {}).items()}
    hand = _main_hand(facts)
    return next((item for item in MELEE_WEAPONS if held.get(item, 0) > 0), hand if hand in MELEE_WEAPONS else None)


def fight_weapon(facts: Mapping[str, Any]) -> str | None:
    """Even without a weapon the Body can swing what it holds."""
    hand = _main_hand(facts)
    return ready_melee_weapon(facts) or (hand if hand and hand != "nothing" else None)


def armour_of(facts: Mapping[str, Any]) -> tuple[int, int] | None:
    """The armour points and toughness of what the Body wears; None when unread or a piece is not in ARMOUR_POINTS."""
    armor = facts.get("armor")
    if not isinstance(armor, Mapping):
        return None
    worn = [str(item).removeprefix("minecraft:") for item in armor.values() if item]
    if any(item not in ARMOUR_POINTS for item in worn):
        return None
    return (sum(ARMOUR_POINTS[item] for item in worn),
            sum(ARMOUR_TOUGHNESS.get(item.partition("_")[0], 0) for item in worn))


def through_armour(blow: float, armour: tuple[int, int]) -> float:
    """What a blow takes from the Body through its armour, by the game's armour rule."""
    points, toughness = armour
    return blow * (1 - min(20.0, max(points / 5, points - 4 * blow / (toughness + 8))) / 25)


def fight_trade_words(mobs: list[Mapping[str, Any]], facts: Mapping[str, Any], weapon: str | None) -> str:
    """The trade of a melee fight, said as facts a player weighs: what each
    creature's blow takes before armour against the Body's health and armour,
    and how many blows of the weapon its health takes, as the Body counts
    them for that weapon (blow_by_item). Offered only "fight
    back against the Warden in melee with the iron_sword", the fight was
    chosen again and again while two of its blows took most of the Body's
    health, and its 500 health took about 84 of the sword's."""
    words = ""
    health = facts.get("health")
    striking = sorted((mob for mob in mobs if isinstance(mob.get("strikes_for"), (int, float))
                       and not isinstance(mob["strikes_for"], bool) and mob["strikes_for"] > 0),
                      key=lambda mob: -mob["strikes_for"])
    alive = [mob for mob in mobs if isinstance(mob.get("health"), (int, float)) and mob["health"] > 0]
    blows = "with bare hands" if weapon is None else f"of the {weapon}"

    def count(mob: Mapping[str, Any]) -> str:
        # The Body's own count for this weapon (blow_by_item): one source for every count of blows.
        n = mob_facts.blows_with(mob, weapon)
        return f"{n} blow{'' if n == 1 else 's'}"
    if striking and isinstance(health, (int, float)) and health > 0:
        # The first creature's blows against the Body's health, through its
        # armour when what it wears is known: said only as "strikes for 16" and
        # "the Body has 20 health (armour 15)", running lost weight in replayed
        # Warden frames; with the count of its blows the Body's health takes,
        # running gained a little.
        first, *rest = striking
        armour = armour_of(facts)
        blow = first["strikes_for"] if armour is None else through_armour(first["strikes_for"], armour)
        n = max(1, math.ceil(health / blow))
        through = "" if armour is None else f", {round(blow, 1):g} through the Body's armour {armour[0]}"
        words += (f" The {first['name']} strikes for {first['strikes_for']:g} before armour{through}: "
                  f"{n} of its blows take{'s' if n == 1 else ''} the Body's {body_health_text(health)} health")
        if len(alive) == 1 and alive[0] is first and not rest and mob_facts.blows_with(first, weapon) is not None:
            return words + f", while its {first['health']:.0f} health takes about {count(first)} {blows}."
        words += "."
        if rest:
            said = _and([f"the {rest[0]['name']} strikes for {rest[0]['strikes_for']:g}"]
                        + [f"the {mob['name']} for {mob['strikes_for']:g}" for mob in rest[1:]])
            words += f" {said[0].upper()}{said[1:]} before armour."
    if not alive:
        return words
    if any(mob_facts.blows_with(mob, weapon) is None for mob in alive):
        whose = f"its {alive[0]['health']:.0f} health" if len(alive) == 1 else "their health"
        return words + f" How many blows {blows} {whose} takes is unknown."
    if len(alive) == 1:
        return words + f" Its {alive[0]['health']:.0f} health takes about {count(alive[0])} {blows}."
    first, *rest = alive
    said = _and([f"the {first['name']}'s {first['health']:.0f} health takes about {count(first)}"]
                + [f"the {mob['name']}'s {mob['health']:.0f} about {count(mob)}" for mob in rest])
    return words + f" {'With bare hands' if weapon is None else f'With the {weapon}'}, {said}."


def target_trade(target: Mapping[str, Any] | None, facts: Mapping[str, Any], *,
                 group: list[dict[str, Any]] | None = None) -> str:
    """Only the binding varies between a new call, a rule and carrying on."""
    if target is None:
        return " Target: not observed; time unknown."
    weapon = fight_weapon(facts)
    seconds = mob_facts.kill_s_with(target, weapon)
    if seconds is None and _main_hand(facts) == (weapon or "nothing"):
        seconds = mob_facts.kill_s(target)
    if seconds is None and exposure.HERE not in facts:
        # Legacy samples without timing: retain the multi-target call's list of blows.
        return fight_trade_words(group or [target], facts, weapon)
    trade = fight_trade_words([target], facts, weapon)
    time = f"at soonest {seconds:g} s" if seconds is not None else "time unknown"
    return f" Target: {target['name']} at {target['dist']:.1f} blocks, {time} with {weapon or 'bare hands'}." + trade


def exchange_facts(facts: Mapping[str, Any]) -> dict[str, Any]:
    """One sample for the frame and the dispatch receipt. No extrapolation from distance or inventory."""
    cell = exposure.here(facts)
    sources = None
    if cell is not None:
        observed = cell.reaching() + tuple(s for s in cell.sources if not s.acts)
        sources = [dict(id=s.id, name=s.name, way=s.way, earliest_s=s.earliest_s, health=s.health)
                   for s in observed]
    effect = facts['choice_effect'] if isinstance(facts.get('choice_effect'), Mapping) else {}
    before, age = effect.get('health'), effect.get('age_s')
    if not _number(before):
        before, age = facts.get('health_before', facts.get('health_previous')), facts.get('vital_age_s')
    armour = armour_of(facts)
    hand = facts.get('offhand_item')
    visible = [m for m in _run_mobs(hostiles(facts)) if m.get('in_sight') is True]
    escape = protection_plan('move_away', {'from_hostiles': True}, facts)
    shelter = protection_plan('shelter_in_place', {}, facts)
    return dict(snapshot_seq=facts.get('snapshot_seq'), position=facts.get('position', facts.get('pos')),
                visible=sorted(str(m['id']) for m in visible), sources=sources,
                health=facts.get('health'), health_before=before, age_s=age,
                armour=armour[0] if armour else None, weapon=fight_weapon(facts),
                offhand=hand.removeprefix('minecraft:') if isinstance(hand, str) else None,
                drops_beside=facts.get('drops_beside'), fall=facts.get('fall'),
                escape={k: escape[k] for k in ('reason', 'to', 'ticks', 'budget_ticks') if k in escape} or None,
                shelter={k: shelter[k] for k in ('reason', 'dry_cell', 'blocks_needed', 'blocks_held', 'depth')
                         if k in shelter} or None)


def exchange_words(facts: Mapping[str, Any], *, fighting: bool = False) -> str:
    """Shared pressure, said once per question, independently of the option's bound target."""
    near = hostiles(facts)
    cell = facts.get(exposure.HERE)
    if not fighting and not (isinstance(cell, Mapping) and cell.get('sources')):
        if not melee_target(near, facts) or (exposure.HERE not in facts and not any('in_sight' in m for m in near)):
            return ''
    e = exchange_facts(facts)
    parts = [f"{len(e['visible'])} visible hostiles within {FLEE_CAP:g} blocks"]
    sources = e['sources']
    if sources is None:
        parts.append('arrival unknown')
    else:
        arrivals = [s for s in sources if s['earliest_s'] is not None]
        soon = sum(s['earliest_s'] <= 2 for s in arrivals)
        parts.append(f"Exposure here: {len(arrivals)} sources, {soon} at ≤2 s (minimum times, not certain hits)")
        parts.extend(f"{s['name']} {s['way']} {s['earliest_s']:g} s ({s['health']:g} health)" for s in arrivals[:6])
        if len(sources) > len(arrivals):
            parts.append(f"{len(sources) - len(arrivals)} arrival unknown")
    hp, before, age = e['health'], e['health_before'], e['age_s']
    if _number(hp) and _number(before):
        parts.append(f"health {before:.2f}→{hp:.2f}" + (f" in {age:.1f} s" if _number(age) else ""))
    parts.append(f"armour {e['armour'] if e['armour'] is not None else 'unknown'}")
    parts.append('off hand ' + ('unknown' if e['offhand'] is None else e['offhand'] or 'empty'))
    if edge := drops_beside_sentence(facts):
        parts.append(edge)
    if isinstance(e['fall'], Mapping) and _number(e['fall'].get('ground_below')):
        parts.append(f"falling, ground {e['fall']['ground_below']:g} blocks below")
    parts.append('escape ' + (escape_words(e['escape']) if e['escape'] else 'unknown'))
    if shelter := e['shelter']:
        parts.append('seal: ' + (shelter.get('reason') or f"{shelter.get('blocks_needed', '?')} blocks needed"))
    return '; '.join(parts)


def hurting_now(mob: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    """The creature is hurting the Body now, as the Body says it: the Body was
    just hurt, and the creature is what hit it (hurt_source) or one the Body's
    exposure names as able to hit it where it stands. The fire a hit sets burns
    on and takes the hurt_source's place, so the last hit alone does not say
    who keeps hitting."""
    mob_id = mob.get("id")
    if not mob_id or not just_hurt(facts):
        return False
    source = _hurt_source(facts)
    if source is not None and source.get("id") == mob_id:
        return True
    cell = exposure.here(facts)
    return cell is not None and any(source.id == mob_id and source.way not in ("place", "drop")
                                    for source in cell.reaching())


def _hurt_target(near: list[dict[str, Any]], facts: Mapping[str, Any]) -> dict[str, Any] | None:
    source = _hurt_source(facts)
    source_id = source.get("id") if source else None
    if source_id:
        matched = next((mob for mob in near if mob.get("id") == source_id), None)
        if matched is not None:
            return matched
    return near[0] if near else None


def _creeper_memory_sentence(facts: Mapping[str, Any]) -> str | None:
    entries = facts.get("creeper_memory")
    if not isinstance(entries, (list, tuple)):
        return None
    # A creeper in view is already in the nearest-mob sentence; only what that
    # sentence cannot say is added: one out of view, and swelling.
    sentences: list[str] = []
    for entry in entries:
        if not isinstance(entry, Mapping) or not entry.get("id"):
            continue
        distance = entry.get("last_seen_distance")
        distance_text = f"{round(distance)} blocks away" if isinstance(distance, (int, float)) else "near"
        if entry.get("in_view"):
            if entry.get("swelling") is True:
                sentences.append(f"The creeper {distance_text} is swelling.")
            continue
        age = entry.get("seconds_since_seen")
        age_text = f"{round(age)} second" + ("" if round(age) == 1 else "s") + " ago" if isinstance(age, (int, float)) else "recently"
        sentence = f"A creeper was {distance_text} {age_text} and is not in view now"
        if entry.get("swelling") is True:
            sentence += "; it was swelling"
        sentences.append(sentence + ".")
    return " ".join(sentences) or None


# Item kinds the game itself treats as one thing, summed for Decision: it reads
# counts but does not add them. On the live 9B Instant, "at least 16 logs" with
# "oak_log 12, birch_log 8" was answered not reached; with "logs 20 in all"
# said beside it, reached.
# Raw meat: the food a furnace cooks into a cooked_ one (food.py's table).
_RAW_MEAT = frozenset(item for item in FOOD if (cooks_to(item) or "").startswith("cooked_"))
_INVENTORY_CLASSES = (
    ("logs", lambda item: item.endswith(("_log", "_wood", "_stem", "_hyphae"))),
    ("planks", lambda item: item.endswith("_planks")),
    ("wool", lambda item: item.endswith("_wool")),
    ("cooked meat", lambda item: item.startswith("cooked_")),
    ("raw meat", lambda item: item in _RAW_MEAT),
    ("food items", lambda item: item in FOOD),
)


def inventory_totals(inventory: Mapping[str, Any]) -> dict[str, int]:
    """A total for each class that two or more kinds in the inventory fall in.

    One kind alone needs no total: its count is already said. A class made of
    exactly the kinds of one already totalled is not said twice.
    """
    totals: dict[str, int] = {}
    said: list[frozenset[str]] = []
    for name, belongs in _INVENTORY_CLASSES:
        kinds: dict[str, int] = {}
        for item, count in inventory.items():
            plain = str(item).removeprefix("minecraft:")
            if isinstance(count, int) and not isinstance(count, bool) and count > 0 and belongs(plain):
                kinds[plain] = count
        members = frozenset(kinds)
        if len(kinds) >= 2 and members not in said:
            totals[name] = sum(kinds.values())
            said.append(members)
    return totals


def inventory_words(inventory: Mapping[str, Any]) -> str:
    """The inventory as every frame says it: each kind and count, then the totals."""
    said = ", ".join(f"{item} {count}" for item, count in inventory.items()) or "empty"
    totals = inventory_totals(inventory)
    if totals:
        said += " (" + "; ".join(f"{name} {count} in all" for name, count in totals.items()) + ")"
    return said


def _inventory(facts: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for key in ("inventory", "inventory_counts"):
        if isinstance(facts.get(key), Mapping):
            return facts[key]
    return None


def meal_item(facts: Mapping[str, Any]) -> str | None:
    """The same usable item must back the question and the action."""
    if _number(facts.get("food")) and facts["food"] >= 20:
        return None
    inventory = facts.get("inventory_usable")
    if not isinstance(inventory, Mapping):
        inventory = _inventory(facts)
    if inventory is None and isinstance(facts.get("foods"), Mapping):
        inventory = facts["foods"]
    item = facts.get("food_item")
    complete = isinstance(facts.get("inventory_usable"), Mapping) or facts.get("inventory_complete") is True
    if isinstance(item, str) and item.strip() and (not complete or (inventory and inventory.get(item))):
        item = item.strip()
    else:
        item = pick_food(inventory) if inventory is not None else None
    return item


def hunger_prevents(facts: Mapping[str, Any]) -> str | None:
    """Survival food mechanics. This says nothing about when to interrupt work."""
    food, health = facts.get("food"), facts.get("health")
    if _number(food):
        if food <= 6:
            return "sprint"
        if food < 18 and _number(health) and 0 < health < 20:
            return "natural healing"
    return None


def held_meal(facts: Mapping[str, Any]) -> str | None:
    """Restore a lost physical capability without moving off a reserved stand."""
    wait = (facts.get("program_work") or {}).get("wait") or {}
    if (wait.get("meanwhile") == "hold" and not wait.get("crossing")
            and not facts.get("missing") and not facts.get("stale") and meal_item(facts)):
        return hunger_prevents(facts)
    return None


def meal_words(item: str, facts: Mapping[str, Any] | None = None) -> str:
    entry = FOOD.get(item.removeprefix("minecraft:"), {})
    effects = [f"+{entry['hunger']} food"] if "hunger" in entry else []
    if "harm" in entry:
        effects.append(entry["harm"])
    if cooked := cooks_to(item.removeprefix("minecraft:")):
        effects.append(f"cooked +{FOOD[cooked]['hunger']}")
    words = f"Eat {item}" + (" (" + ", ".join(effects) + ")" if effects else "") + "."
    if facts and hostiles(facts):
        words += " Hands busy until the bite finishes. Cannot attack or block while eating."
    cell = exposure.here(facts) if facts else None
    if cell and any(s.way == "shot" and s.via in {"here", "flight"} for s in cell.reaching()):
        words += " Exposed to shots. Eating prevents blocking. Hunger only improves after the bite."
    return words


def worn_words(facts: Mapping[str, Any]) -> str | None:
    """What the Body wears and holds in the off hand. Said apart from the
    inventory: worn armour was listed among the carried items, and a Body in
    full iron armour read like one carrying it."""
    parts = []
    armor = facts.get("armor")
    if isinstance(armor, Mapping):
        worn = [str(item).removeprefix("minecraft:") for item in armor.values()
                if isinstance(item, str) and item and item.removeprefix("minecraft:") != "air"]
        if worn:
            parts.append(", ".join(worn))
    off = str(facts.get("offhand_item") or "").removeprefix("minecraft:")
    if off and off != "air":
        parts.append(f"{off} in the off hand")
    return "; ".join(parts) or None


def inventory_slots_used(facts: Mapping[str, Any]) -> list[int] | None:
    """[used, all] of the 36 hotbar and inventory slots; armour, offhand and the crafting grid are not counted."""
    return bag_slots_used(facts.get("inventory_slots"))


def transfer_capacity(facts: Mapping[str, Any], item: str | None = None,
                     amount: int | None = None, destination: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Return observed transfer capacity without choosing what to discard."""
    slots = facts.get("inventory_slots")
    if not isinstance(slots, (list, tuple)):
        return None
    wanted = str(item or "").removeprefix("minecraft:") or None
    empty = 0
    compatible = 0
    displaced: list[dict[str, Any]] = []
    for row in slots:
        if not isinstance(row, Mapping):
            continue
        try:
            slot = int(row.get("slot", -1))
        except (TypeError, ValueError):
            continue
        if not 0 <= slot < 36:
            continue
        if row.get("empty") is True or not row.get("item"):
            empty += 1
            continue
        name = str(row.get("item") or "").removeprefix("minecraft:")
        count = row.get("count") if isinstance(row.get("count"), int) else None
        if wanted and name == wanted and count is not None:
            compatible += max(0, int(row.get('maxStack') or 64) - count)
        elif wanted and amount:
            displaced.append({"slot": slot, "item": name, "count": count})
    destination_observed = destination is not None or facts.get("transfer_destination_observed") is True
    in_reach = (destination.get("in_reach") if isinstance(destination, Mapping)
                else facts.get("transfer_destination_in_reach"))
    return {"item": wanted, "requested": amount, "compatible_stack_space": compatible if wanted else None,
            "empty_slots": empty, "destination_observed": destination_observed,
            "destination_in_reach": in_reach if isinstance(in_reach, bool) else None,
            "would_displace": displaced}


def inventory_capacity(facts: Mapping[str, Any], item: str | None = None,
                       amount: int | None = None, destination: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Compatibility name used by Agent and Decision inventory readers."""
    return transfer_capacity(facts, item, amount, destination)


def inventory_space(facts: Mapping[str, Any]) -> str | None:
    """How full the inventory is, in the frame's words."""
    used = facts.get("inventory_slots_used")
    if not (isinstance(used, (list, tuple)) and len(used) == 2 and all(isinstance(n, int) for n in used)):
        return None
    return f"{used[0]} of {used[1]} inventory slots are used."


def body_health_text(health: float) -> str:
    """Keep sub-point readings distinct from death, even below a hundredth of a point."""
    return f"{health:.2g}" if 0 < health < 1 else f"{health:.0f}"


def dead(facts: Mapping[str, Any]) -> bool:
    """Health 0 in a fresh sample; a stale one (the read after it failed) proves no death."""
    health = facts.get("health")
    return facts.get("stale") is not True and isinstance(health, (int, float)) and health <= 0


def breathing(facts: Mapping[str, Any]) -> bool:
    """The head is out of liquid, or the air is climbing back: the Body
    breathes, whatever the air supply still is."""
    air, before = facts.get("oxygen"), facts.get("oxygen_before")
    # Drowning damage resets a negative counter to zero while still submerged.
    rising = _number(air) and _number(before) and air > max(0, before)
    return facts.get("head_in_liquid") is False or (facts.get("head_in_liquid") is not True and rising)


def health_lost_sentence(facts: Mapping[str, Any]) -> str | None:
    """How long ago the Body last lost health, as its health samples measured it; nothing while the just-hurt
    sentence says it."""
    if just_hurt(facts):
        return None
    ago, kept = facts.get("health_lost_ago_s"), facts.get("health_kept_s")
    if isinstance(ago, (int, float)) and not isinstance(ago, bool):
        return f"The Body last lost health {_seconds_words(ago)} ago."
    if isinstance(kept, (int, float)) and not isinstance(kept, bool) and kept >= 1:
        return f"The Body has lost no health in the last {_seconds_words(kept)}."
    return None


def _body_sentence(facts: Mapping[str, Any]) -> str:
    if dead(facts):
        return "The Body has died."
    parts: list[str] = []
    if facts.get("stale") is True:
        age = facts.get("sample_age_s")
        parts.append("The latest Body read failed; these facts are "
                     + (f"{age:.0f} s old." if _number(age) else "of unknown age."))
    health, food, air = facts.get("health"), facts.get("food"), facts.get("oxygen")
    # A sample without a vital says so: unknown is neither 0 nor full.
    sampled = facts.get("position", facts.get("pos")) is not None
    if isinstance(health, (int, float)):
        parts.append(f"Health is {body_health_text(health)} of 20.")
        lost_ago = health_lost_sentence(facts)
        if lost_ago:
            parts.append(lost_ago)
    elif sampled:
        parts.append("Health was not reported.")
    effects = effect_words(facts.get("effects"))
    if effects:
        parts.append("Effects on the Body: " + "; ".join(effects) + ".")
    bed_fact = dragon_bed_sentence(facts)
    if bed_fact:
        parts.append(bed_fact)
    if end_bed_options(facts) and bed_explodes(facts):
        parts.append("Using a bed here causes an explosion.")
    # Said as observed: with health alone, a Body burning in lava read as
    # "just hurt".
    burning = burning_words(facts.get("on_fire"), facts.get("fire_ticks"), facts.get("fire_resistant"), facts.get("effects"))
    if facts.get("in_lava") is True:
        parts.append("The Body is in lava and is burning." if burning else "The Body is in lava.")
    if burning:
        parts.append(f"The Body is {burning}.")
        if "water_route" in facts and water_route(facts) is None:
            parts.append("No walk to water is visible now.")
    inside = inside_block_sentence(facts)
    if inside:
        parts.append(inside)
    fall = facts.get("fall")
    if isinstance(fall, Mapping):
        parts.append(body_fall_sentence(fall, health))
    if potential := potential_flow_sentence(facts):
        parts.append(potential)
    if in_hurting_place(facts) and facts.get("in_lava") is not True:
        place = facts["hurting_place"]
        flow_ticks = place.get("lava_flow_in_ticks")
        flowing_in = place.get("imminent") is not False and _number(flow_ticks) and flow_ticks > 0
        # Said as a place, never as a kind of danger, with its cost and the
        # way out: in replayed frames this wording kept leaving near where
        # naming the kind of place had it; without the way out it fell by half.
        # Lava that is only on its way takes nothing yet, and is said as such.
        if place.get("health_a_second") or not flowing_in:
            parts.append("The Body is standing in a place that takes health: it keeps losing health for as long as"
                         " it stays, and a step out of it stops damage from that place.")
        if flowing_in:
            seconds = flow_ticks / 20
            parts.append(f"Lava can flow into the Body's cell in about {seconds:g} second{'s' if seconds != 1 else ''}.")
    hurt = hurt_here(facts)
    if hurt is not None:
        parts.append(hurt_here_sentence(hurt, facts.get("health")))
    instinct = instinct_sentence(facts)
    if instinct:
        parts.append(instinct)
    edge = drops_beside_sentence(facts)
    if edge:
        parts.append(edge)
    shot = last_shot_sentence(facts)
    if shot:
        parts.append(shot)
    respawn = facts.get("respawn_point")
    if isinstance(respawn, Mapping) and respawn.get("gone"):
        parts.append("The last respawn bed or anchor is gone. Until a new point is set, death leads to world spawn.")
    elif isinstance(respawn, Mapping) and isinstance(respawn.get("pos"), (list, tuple)):
        dimension = str(respawn.get("dimension") or "unknown").removeprefix("minecraft:")
        block = str(respawn.get("block") or "bed").removeprefix("minecraft:")
        point = f"Your respawn point is the {block} at {_position(respawn['pos'])} in the {dimension}."
        nearby = facts.get("respawn_hostiles")
        if isinstance(nearby, Mapping) and nearby.get("observed") is True:
            mobs = nearby.get("entities") if isinstance(nearby.get("entities"), (list, tuple)) else []
            point += (f" Hostile mobs observed in the respawn area's entity sample: {len(mobs)}."
                      if mobs else " No hostile mob was in the respawn area's entity sample.")
        elif isinstance(nearby, Mapping):
            point += " Hostile mobs near it were not observed in this frame."
        parts.append(point)
    if isinstance(food, (int, float)):
        parts.append(f"Hunger is {food:.0f} of 20.")
        if hunger_prevents(facts) == "sprint":
            parts.append(f"Food is {food:.0f}; the Body cannot sprint.")
    elif sampled:
        parts.append("Hunger was not reported.")
    under_water = facts.get("in_lava") is not True and (
        _head_under_water(facts) or (facts.get("head_in_liquid") is None and facts.get("submerged") is True)
    )
    if under_water:
        if _underwater_air_protected(facts) or not _number(air):
            parts.append("The head is under water.")
        elif air <= 0:
            parts.append("Air supply is empty; the Body is under water and is drowning.")
        else:
            # Translate the air counter at its normal rate into the approximate cost of staying under.
            seconds = _seconds_words(_air_seconds(air))
            parts.append("The Body is using up its air underwater. "
                         f"If it remains underwater, drowning damage begins in about {seconds}.")
    if not under_water and facts.get("in_water") is True:
        parts.append("The Body is in water.")
    if not under_water and isinstance(air, (int, float)):
        air_before = facts.get("oxygen_before")
        if air >= AIR_FULL:
            parts.append("Air supply is full.")
        elif facts.get("head_in_liquid") is False:
            if isinstance(air_before, (int, float)) and air > air_before:
                parts.append(
                    f"The Body is breathing again: air supply was {air_before:.0f} {_ago(facts, 'oxygen_age_s')} ago "
                    f"and is {air:.0f} of {AIR_FULL} now."
                )
            else:
                parts.append(f"The head is out of liquid; air supply is {air:.0f} of {AIR_FULL} now.")
        elif air <= 0:
            parts.append("Air supply is empty; the Body is under water and is drowning.")
        elif facts.get("head_in_liquid") is not True and isinstance(air_before, (int, float)) and air > air_before:
            parts.append(
                f"The Body is breathing again: air supply was {air_before:.0f} {_ago(facts, 'oxygen_age_s')} ago "
                f"and is {air:.0f} of {AIR_FULL} now."
            )
        elif isinstance(air_before, (int, float)):
            parts.append(
                "The head is under water and the Body cannot breathe: air supply was "
                f"{air_before:.0f} {_ago(facts, 'oxygen_age_s')} ago and is {air:.0f} of {AIR_FULL} now."
            )
        else:
            parts.append(
                "The head is under water and the Body cannot breathe: air supply is "
                f"{air:.0f} of {AIR_FULL} now."
            )
    water = facts.get('water_mobility')
    progress = water.get('air_progress') if isinstance(water, Mapping) else None
    if isinstance(progress, Mapping):
        if progress.get('reason') == 'stalled':
            parts.append('The swim stalled; the route was recalculated.')
        if progress.get('state') == 'no_way_to_air':
            parts.append('No swim route to air was found.' if water.get('dig_to_air') else
                         'No swim route to air or diggable opening overhead was found.')
        elif progress.get('state') == 'descending':
            parts.append('The route to air goes down first.')
        elif progress.get('state') == 'opening':
            parts.append('The Body is breaking a way to air.')
    if just_hurt(facts):
        parts.append(
            f"The Body was just hurt: health fell from {body_health_text(facts['health_before'])} "
            f"to {body_health_text(health)} in the last {_ago(facts)}."
        )
    hurt_source = _hurt_source_sentence(facts)
    if hurt_source:
        parts.append(hurt_source)
    # Said across actions: each frame alone looked like the first one, and
    # moving away was chosen until the Body died, again and again. On the
    # recorded frames that carry this fact it was still chosen a few times
    # (nearly all before); "has not stopped the harm" left it in about a
    # third, and "the mobs kept reaching it" handed most to the Agent.
    repeat = facts.get("protection_repeat")
    choice = repeat.get("choice") if isinstance(repeat, Mapping) else None
    words = _REPEAT_WORDS.get(choice) if isinstance(choice, str) else None
    if isinstance(choice, str) and choice.startswith(RULE_PREFIX):
        words = ("Following the Agent's rule", "followed the Agent's rule")
    if words:
        doing, done = words
        outcomes = []
        if repeat.get("failed"):
            outcomes.append(f"{repeat['failed']} of them reported failure")
        if repeat.get("hurt"):
            outcomes.append(f"was hurt again during {repeat['hurt']} of them")
        parts.append(
            f"{doing} has not helped: the Body has {done} {repeat['count']} times "
            f"in the last {_ago(repeat, 'age_s')} and " + " and ".join(outcomes) + "."
        )
    effect = choice_effect_sentence(facts)
    if effect:
        parts.append(effect)
    return " ".join(parts)


def choice_effect_sentence(facts: Mapping[str, Any]) -> str | None:
    """Report measurements since dispatch. A cleared hazard alone cannot establish causality."""
    effect = facts.get("choice_effect")
    if not isinstance(effect, Mapping) or not effect.get("label") or not _number(effect.get("age_s")):
        return None
    changes = []
    then, now = effect.get("health"), facts.get("health")
    if _number(then) and _number(now):
        changes.append(f"health {then:.1f}→{now:.1f}")
    then, now = effect.get("oxygen"), facts.get("oxygen")
    if _number(then) and _number(now) and min(then, now) < AIR_FULL:
        changes.append(f"air {then:.0f}→{now:.0f}")
    if not changes:
        return None
    return f"Since {effect['label']} started, {', '.join(changes)} in {effect['age_s']:.0f} s."


def _main_hand(facts: Mapping[str, Any]) -> str | None:
    """The observed main-hand item, said beside the inventory.  Said inside
    the body sentence it was overlooked when an intent named both an item and
    holding it.  An unobserved hand is left out, never written as empty."""
    selected = facts.get("selected_item")
    if dead(facts) or facts.get("selected_item_known") is False or not isinstance(selected, str):
        return None
    return selected or "nothing"


def _threat_sentence(facts: Mapping[str, Any]) -> str:
    near = hostiles(facts)
    memory_sentence = _creeper_memory_sentence(facts)
    if near:
        now = round(near[0]["dist"])
        before = facts.get("hostile_dist_before")
        if (near[0].get("id") and near[0].get("id") == facts.get("hostile_id_before")
                and isinstance(before, (int, float)) and round(before) - now >= 1):
            # Said as a change. As a still distance, a zombie walking in
            # was "safe" every frame and the Body was killed; with this
            # sentence those recorded frames were all in danger, and still or retreating mobs stayed
            # safe. Only "coming closer" is said: "moving away" turned a just
            # hurt, knocked-back frame from in danger to safe.
            age = facts.get("vital_age_s")
            ago = f"{round(age)} seconds ago" if isinstance(age, (int, float)) else "a few seconds ago"
            base = (f"Nearest hostile mob: {near[0]['name']}, {now} blocks away and coming closer: "
                    f"it was {round(before)} blocks away {ago}.")
        else:
            base = f"Nearest hostile mob: {near[0]['name']}, {near[0]['dist']:.0f} blocks away."
    else:
        base = "No hostile mob is in view."
    return " ".join(part for part in (base, seen_sentence(facts), memory_sentence) if part)


def _position(value: Any) -> str | None:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            return "[" + ", ".join(f"{float(part):.1f}" for part in value) + "]"
        except (TypeError, ValueError):
            return None
    return None


def scoop_water_offered(facts: Mapping[str, Any]) -> bool:
    """A water source within reach and an empty bucket carried."""
    if not _cell(facts.get("water_source_in_reach")):
        return False
    inventory = _inventory(facts) or {}
    return any(str(item).removeprefix("minecraft:") == "bucket" and count > 0 for item, count in inventory.items())


def fall_harm(fall: Mapping[str, Any]) -> int | None:
    """Health a plain landing takes, by the game's rule: one per block past
    the first three. Armour does not lessen it."""
    below = fall.get("ground_below")
    if fall.get("void_below") or fall.get("lands_on") in (None, "water") or fall.get("into_liquid") or not isinstance(below, (int, float)):
        return None
    if _number(damage := fall.get("damage")) and damage >= 0:
        return math.ceil(damage)
    # Old observations did not distinguish a stalagmite tip from its base.
    if fall.get("lands_on") == "pointed_dripstone":
        return None
    return max(0, math.ceil(float(fall.get("fallen") or 0) + float(below) - SAFE_FALL_BLOCKS))


def cushion_fall_offered(facts: Mapping[str, Any]) -> bool:
    """Physical facts only: falling onto ground (not water, not the void),
    a water bucket carried, water that stays (not the Nether), and a fall long
    enough to hurt at all. Whether it is worth it is Decision's to read."""
    fall = facts.get("fall")
    if not isinstance(fall, Mapping) or fall.get("void_below") or fall.get("lands_on") in (None, "water") or fall.get("into_liquid"):
        return False
    below = fall.get("ground_below")
    if not isinstance(below, (int, float)) or below <= 0:
        return False
    if fall_harm(fall) == 0:
        return False
    if facts.get("dimension") == "minecraft:the_nether":
        return False
    inventory = _inventory(facts) or {}
    return any(str(item).removeprefix("minecraft:") == "water_bucket" and count > 0 for item, count in inventory.items())


def inside_block_cells(facts: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The blocks the Body is inside (Body fact ``inside_block``), head first."""
    cells = facts.get("inside_block")
    if not isinstance(cells, (list, tuple)):
        return []
    return [cell for cell in cells if isinstance(cell, Mapping) and _cell(cell.get("pos"))
            and cell.get("part") in ("head", "feet")]


def head_inside_block(facts: Mapping[str, Any] | None) -> bool:
    return isinstance(facts, Mapping) and any(cell["part"] == "head" for cell in inside_block_cells(facts))


def _inside_words(cells: list[Mapping[str, Any]]) -> str:
    return " and ".join(f"{str(cell.get('block') or 'a block').replace('_', ' ')} at {_cell(cell['pos'])}" for cell in cells)


def inside_block_sentence(facts: Mapping[str, Any]) -> str:
    """Said with its cost: buried by falling gravel, Bodies stood and walked
    in frames that never said a block filled their head, until they died."""
    cells = inside_block_cells(facts)
    if not cells:
        return ""
    head = [cell for cell in cells if cell["part"] == "head"]
    feet = [cell for cell in cells if cell["part"] == "feet"]
    said = []
    if head:
        said.append(f"its head is inside {_inside_words(head)}")
    if feet:
        said.append(f"its feet are inside {_inside_words(feet)}")
    sentence = "The Body is inside blocks: " + "; ".join(said) + "."
    if head:
        sentence += (" With a block in its head it loses health every half second and cannot walk out;"
                     " only breaking the block frees it.")
    return sentence


def hurt_here(facts: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The Body's count of hurts from the place it stands on now (not a mob's
    blow, an arrow or an effect it carries), whatever the place holds."""
    hurt = facts.get("hurt_here")
    return hurt if isinstance(hurt, Mapping) and isinstance(hurt.get("times"), int) and hurt["times"] > 0 else None


# How recent a fall in health or a landed hit still counts as harm now: the
# nearest edge of the vital baseline, so a Body hurt and then left alone for a
# few seconds is no longer said to be harmed.
HARM_RECENT_S = VITAL_BASELINE_S[0]


def _health_falling(facts: Mapping[str, Any]) -> bool:
    """Health fell within HARM_RECENT_S, as the Body's health samples measured
    it; a frame read without its samples falls back on the baseline compare."""
    ago = facts.get("health_lost_ago_s")
    if _number(ago):
        return ago <= HARM_RECENT_S
    return just_hurt(facts)


def _hit_landed(facts: Mapping[str, Any]) -> bool:
    """The client's last damage event landed within HARM_RECENT_S."""
    source = facts.get("hurt_source")
    age = source.get("seconds_since_hurt", source.get("age_s")) if isinstance(source, Mapping) else None
    return _number(age) and age <= HARM_RECENT_S


# What the Body is in that takes its health, one row per Body fact, as the harm sentences say it; the
# first row that holds is said (a Body in lava is on fire too).
_HARMED_IN = (("in_lava", "in lava"), ("on_fire", "on fire"))


def _head_under_water(facts: Mapping[str, Any]) -> bool:
    return facts.get("head_in_liquid") is True and not any(facts.get(key) is True for key, _ in _HARMED_IN[:1])


def air_rescue(tool: str, params: Mapping[str, Any]) -> bool:
    return tool == 'go_to_surface' or (tool == 'swim' and params.get('goal') in {'surface_and_hold', 'go_ashore'})


def shielding_blow(facts: Mapping[str, Any]) -> bool:
    """The native guard can pass its raised shield to a fight or cover a walk."""
    guard = facts.get("instinct")
    return (isinstance(guard, Mapping) and guard.get("active") == "avert_blow"
            and guard.get("act") == "shield" and not guard.get("held_by_run")
            and facts.get("on_ground") is True and not needs_air(facts)
            and not (facts.get("missing") or facts.get("stale") or dead(facts)))


def can_pass_escape(facts: Mapping[str, Any]) -> bool:
    """Only a local escape shares the chosen walk's purpose. A raised shield
    needs its own live handoff; landing, deflection and rescue keep the keys."""
    guard = facts.get("instinct") or {}
    return (isinstance(guard, Mapping) and guard.get("held_by_run") in (None, "avert_blow")
            and (not guard.get("active") or
                 (guard.get("active") == "avert_blow" and guard.get("act") in ("leave", "back", "strike")))
            and not (needs_air(facts) or facts.get("in_lava") or head_inside_block(facts)))


def guarded_exit(facts: Mapping[str, Any]) -> bool:
    if not shielding_blow(facts) or facts["instinct"].get("can_walk_guarded") is not True:
        return False
    return grounded_exit(facts)


def grounded_exit(facts: Mapping[str, Any]) -> bool:
    """A usable first step from the current feet position, independent of shield ownership."""
    if (facts.get("on_ground") is not True or needs_air(facts) or dead(facts)
            or facts.get("missing") or facts.get("stale") or facts.get("in_lava")):
        return False
    here = _cell(facts.get("position"))
    if not here or not escape_leg(facts.get("escape"), tuple(here)):
        return False
    target = _hurt_target(hostiles(facts), facts)
    return bool(target and _cell(target.get("pos")) and not arena_dodge(target, facts))


def needs_air(facts: Mapping[str, Any]) -> bool:
    """The client's breathing need, including the refill while it treads water."""
    instinct = facts.get("instinct")
    if isinstance(instinct, Mapping):
        if instinct.get("active") == "surface" or instinct.get("held_by_run") == "surface":
            return True
        if isinstance(instinct.get("needs_air"), bool):
            return instinct["needs_air"]
    # Older frames predate needs_air. The client starts breathing below a third of full air.
    return _head_under_water(facts) and low_air(facts)


def low_air(facts: Mapping[str, Any]) -> bool:
    """The same low supply a lite Body sample can show even without the eye fluid field."""
    air = facts.get("oxygen")
    return _number(air) and air < AIR_FULL / 3


def water_air_danger(facts: Mapping[str, Any]) -> bool:
    """Whether the observed air budget is shorter than the observed way up."""
    if not _head_under_water(facts) or _underwater_air_protected(facts):
        return False
    left, way = facts.get("air_left_s"), facts.get("way_up_s")
    if not _number(left) and _number(air := facts.get("oxygen")):
        left = air / AIR_PER_SECOND
    if _number(left) and _number(way) and way >= 0:
        return left < way + AIR_ROUTE_MARGIN_S
    # No measured escape: keep the client's low-air backstop, even on lite frames.
    return needs_air(facts) or (_number(left) and left < AIR_FULL / (3 * AIR_PER_SECOND))


def planned_water(facts: Mapping[str, Any]) -> bool:
    plan = facts.get("water_plan")
    return isinstance(plan, Mapping) and plan.get("planned") is True


def water_flow_hazard(facts: Mapping[str, Any]) -> bool:
    """A Body fact that its current carries it toward a damaging cell."""
    water = facts.get("water_mobility")
    return isinstance(water, Mapping) and water.get("flow_hazard") is True


def air_cost(facts: Mapping[str, Any]) -> str:
    if water_air_danger(facts) and _head_under_water(facts):
        return " This does not bring the head up. Staying under water leaves the Body without air and costs health once air runs out."
    return ""


def harmed_in(facts: Mapping[str, Any]) -> list[str]:
    """Where the Body is that harms it, in words: a row of _HARMED_IN, else a
    place that takes its health; and its head under water."""
    said = [words for key, words in _HARMED_IN if facts.get(key) is True][:1]
    if not said and hurt_here(facts) is not None:
        said.append("where the place takes its health")
    if _head_under_water(facts):
        said.append("with its head under water")
    return said


def air_falling(facts: Mapping[str, Any]) -> bool:
    """The head is under water, the Body is short of air (needs_air: the
    client's own reading) and the air is not climbing back: each second under
    costs air, then health. A head that just went under on near-full air is
    no harm yet."""
    return water_air_danger(facts) and not breathing(facts)


def extinguishing_methods(facts: Mapping[str, Any]) -> dict[str, Any] | None:
    """The same observed stand and walk for review, choice and execution.

    Only a fresh observation that the burn ended clears an encounter's
    earlier review. A missing observation offers no methods and proves no end.
    """
    if facts.get("stale") or facts.get("missing"):
        return {}
    burning = facts.get("on_fire")
    if burning is False:
        return None
    if burning is not True or facts.get("in_lava") or facts.get("in_water"):
        return {}
    methods = {}
    stand = _cell(facts.get("standing_on"))
    if (stand and facts.get("dimension") not in {"minecraft:the_nether", "the_nether", "nether"}
            and any(str(name).removeprefix("minecraft:") == "water_bucket" and _number(count) and count > 0
                    for name, count in (_inventory(facts) or {}).items())):
        methods["put_out_fire"] = stand
    if route := _sampled_water_route(facts):
        methods["step_into_water"] = route
    return methods


def fire_bucket_stand(facts: Mapping[str, Any]) -> list[int] | None:
    """The support of the burning Body, also the face a pour would use."""
    return (extinguishing_methods(facts) or {}).get("put_out_fire")


def can_put_out_fire(facts: Mapping[str, Any]) -> bool:
    """A bucket and footing or a measured walk to water."""
    return bool(extinguishing_methods(facts))


def place_harm(facts: Mapping[str, Any]) -> bool:
    """The place itself harms the Body: it is in lava, on fire with a way to put it out here (water bucket outside the
    Nether, or a walk to water), stands where the place takes health (Body fact ``hurting_place``: a block, a cloud or
    a falling block in its cells, or lava reaching its feet or head cell) or took a hurt there (``hurt_here``), or its
    air falls with its head under water. Residual burning with no way to put it out moves with the Body, so leaving the
    cell does not end it. The one reading of a harmful place: the Decision frame offers leaving it on this."""
    return (facts.get("in_lava") is True or can_put_out_fire(facts) or in_hurting_place(facts)
            or hurt_here(facts) is not None or air_falling(facts)
            or water_flow_hazard(facts))


def harm_now(facts: Mapping[str, Any]) -> bool:
    """The Body is being harmed now: its place harms it (place_harm), it is on
    fire, its health fell in the last few seconds, a hit landed on it, or its
    own reflex is moving it out of harm (Body fact ``instinct``). One source for
    every frame (idle, running, result), for asking whether the Body is in
    danger, for ending a hold, for the fallback while Decision is away and for
    handing the Body back."""
    instinct = facts.get("instinct")
    return (place_harm(facts) or facts.get("on_fire") is True or _health_falling(facts) or _hit_landed(facts)
            or (isinstance(instinct, Mapping) and bool(instinct.get("active"))))


def work_at_risk(facts: Mapping[str, Any]) -> bool:
    """Routine exposure can justify local footwork. Replacing a command needs danger to survival."""
    fall = facts["fall"] if isinstance(facts.get("fall"), Mapping) else {}
    guard = facts["instinct"] if isinstance(facts.get("instinct"), Mapping) else {}
    if (place_harm(facts) or head_inside_block(facts) or needs_air(facts) or water_air_danger(facts)
            or fall.get("void_below") or fall_harm(fall) or guard.get("active") or guard.get("held_by_run")
            or facts.get("heavy_or_repeated_damage") or facts.get("fuse_ticks")
            or any(m.get("swelling") or mob_facts.fuse_ticks(m) is not None for m in hostiles(facts))):
        return True
    hp, before = facts.get("health"), facts.get("health_before")
    if not _number(hp):
        return harm_now(facts)
    # Use the same low-health and cumulative loss margins as a running defence.
    if hp <= LOW_HEALTH or (_health_falling(facts) and _number(before) and before - hp >= HEAVY_LOSS):
        return True
    # Exposure counts a possible push off a ledge as full HP. Require an actual
    # incoming trajectory or close contact before treating that drop as imminent.
    cell = exposure.here(facts)
    if cell:
        for src in cell.reaching():
            if src.estimated or src.way == "drop" or (src.via != "flight" and src.earliest_s != 0):
                continue
            if src.health >= hp or (src.fall_cell and (src.via == "flight" or src.way == "melee")):
                return True
    for shot in direct_hits(facts) + area_impacts(facts):
        damage = shot.get("health", shot.get("damage"))
        landing = shot.get("projected_fall_damage")
        if (shot.get("projected_landing_in") in ("lava", "void")
                or sum(value for value in (damage, landing) if _number(value)) >= hp):
            return True
    return False


def work_held(execution: Mapping[str, Any], context: Mapping[str, Any]) -> bool:
    return not context.get("is_reflex_action") and bool(
        context.get("is_agent_call") or context.get("is_plan") or execution.get("control") == "held")


def melee_eta(facts: Mapping[str, Any], mob: Mapping[str, Any], source: exposure.Source) -> float:
    """Earliest risk from the measured route or current relative motion.
    The strike radius bounds reach. It never proves a hit or opens a path."""
    eta = source.earliest_s
    if (source.estimated or eta <= 0 or mob.get("eye_to_body_clear") is not True
            or facts.get("stale") or facts.get("missing") or facts.get("entities_carried")):
        return eta
    reach = mob.get("strikes_within")
    here, there = _point(facts.get("position", facts.get("pos"))), _point(mob.get("pos"))
    velocity = _point(mob.get("velocity"))
    if not (here and there and velocity and _number(reach) and reach > 0):
        return eta
    own = _point(facts.get("velocity")) or (0., 0., 0.)
    gap = tuple(b - a for a, b in zip(here, there))
    closing = tuple(a - b for a, b in zip(own, velocity))
    approach = sum(x * v for x, v in zip(gap, closing))
    # First intersection with the reach envelope. A lateral pass can
    # have a positive closing speed and still miss by several blocks.
    if approach <= 0:
        return eta
    outside = sum(x*x for x in gap) - reach*reach
    discriminant = approach*approach - sum(v*v for v in closing) * outside
    if discriminant < 0:
        return eta
    return min(eta, max(0., outside) / (approach + math.sqrt(discriminant)))


def work_withheld(tool: str, execution: Mapping[str, Any], context: Mapping[str, Any], *,
                  asked: Mapping[str, Any] | None = None) -> tuple[str, ...]:
    """The same interruption boundary at question time and when an answer arrives."""
    if not work_held(execution, context):
        return ()
    facts = execution.get("facts") or {}
    # The client's CIRCLING_MS uses 15 s without progress. A long dig alone is not failure.
    idle = execution.get("since_progress_s")
    if (work_at_risk(facts) or execution.get("phase") in ("builder_paused", "path_calculation_failing")
            or (_number(idle) and idle >= 15)):
        return ()
    # Any tool can include a walk (including pickup after a kill).
    if not (facts.get("missing") or facts.get("stale")):
        # A lite movement update cannot disprove the contact that opened
        # this question. Keep the paired positions until a new entity read.
        sample = asked if asked and facts.get("entities_carried") else facts
        here = exposure.here(sample)
        melee = {src.id: src for src in here.sources if src.id and src.acts and
                 src.way == "melee" and not src.estimated} if here else {}
        for mob in hostiles(sample):
            src = melee.get(mob.get("id"))
            exposed = mob.get("eye_to_body_clear") is True or mob.get("aggressive") or mob.get("recent_attacker")
            if contact_now(sample, mob):
                return ()
            if src and exposed:
                eta = melee_eta(sample, mob, src)
                # A closing pair can meet during the next full sample (1 s)
                # plus scoring (~0.6 s). Do not extend static range estimates.
                if eta <= 1.0 or (eta < src.earliest_s and eta <= 1.6):
                    return ()
    blocked = ("shield", "move_away", "engage", "ranged", "stay_put")
    if endangered(facts):
        blocked += ("eat",)
    # Even a temporary step can back out of the doorway. Dodge an actual
    # attack on the existing claim, not a possible line of fire.
    if step_owner(tool, execution) and (direct_hits(facts) or area_impacts(facts)
                                        or any(contact_now(facts, m) for m in hostiles(facts))):
        return blocked
    return blocked + STEP_OPTIONS


def successor_basis(facts: Mapping[str, Any]) -> dict[str, Any]:
    """The legacy continuation approval basis."""
    return {"hostiles_in_view": sorted(str(mob.get("id") or mob["name"]) for mob in hostiles(facts)),
            "harmed_now": harm_now(facts)}


def successor_context(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Stable context for a successor preview and its settlement check."""
    if not facts or facts.get("missing") or dead(facts):
        return {"successor_sample": False}
    context = {"successor_sample": True, "dimension": dimension_id(facts.get("dimension")),
               "daylight_phase": phase_of(facts), "harmed_now": harm_now(facts)}
    if any(isinstance(facts.get(key), (Mapping, list, tuple)) for key in HOSTILE_KEYS):
        context["close_threat"] = close_threat(facts)
    return context


def screened_shooters(facts: Mapping[str, Any], cell: exposure.Cell) -> set[str]:
    """Only a range bound through measured cover. A second way to hit wins.
    Keep the bound in the exposure grid and in the tactical description.
    It cannot by itself take the Body away from work or hold a hand-back.
    """
    if facts.get("stale") or facts.get("missing") or just_hurt(facts):
        return set()
    possible = {s.id for s in cell.reaching() if s.id and s.way == "shot" and s.estimated}
    if not possible:
        return set()
    possible.difference_update(s.id for s in cell.reaching() if s.way != "shot" or not s.estimated)
    return {str(m["id"]) for m in hostiles(facts) if str(m.get("id")) in possible
            and m.get("eye_to_body_clear") is False and m.get("in_sight") is not True}


def contact_now(facts: Mapping[str, Any], mob: Mapping[str, Any]) -> bool:
    """Direct game measurement. A range estimate alone never overturns a missing walk."""
    return (mob.get("melee_contact") is True and mob.get("eye_to_body_clear") is not False
            and not facts.get("stale") and not facts.get("missing"))


def direct_shooter(mob: Mapping[str, Any]) -> bool:
    """Current line of fire plus evidence directed at us. The walk sample may still be catching up."""
    shot = mob.get("shoots")
    if not isinstance(shot, Mapping) or mob.get("eye_to_body_clear") is not True or not _number(shot.get("range")):
        return False
    squared = mob.get("dist2")
    if not _number(squared):
        squared = mob["dist"] ** 2
    limit = shot.get("tracking_range") if mob.get("recent_attacker") else None
    return (0 <= squared <= (limit if _number(limit) else shot["range"]) ** 2 and shot["range"] > 0
            and (mob.get("recent_attacker") is True
                 or (mob.get("facing_body") is True
                     and (mob.get("charging_shot") is True or mob.get("aggressive") is True))))


def reaching_creatures(facts: Mapping[str, Any]) -> list[tuple[str, float | None]]:
    """The creatures that can hurt the Body where it stands within the Body's
    horizon (exposure, the one reading of who can reach it), the soonest first,
    each with the second it first can; read as the hostiles within their
    blow's reach now when the exposure facts are unknown."""
    cell = exposure.here(facts)
    if cell is not None:
        screened = screened_shooters(facts, cell)
        observed = hostiles(facts)
        contact = {str(m["id"]): m["name"] for m in observed if m.get("id") and contact_now(facts, m)}
        covered = contact.keys() | {s.id for s in cell.sources if s.acts}
        direct = [(m["name"], None) for m in observed if m.get("id") not in covered and direct_shooter(m)]
        return [(name, 0.0) for name in contact.values()] + direct + [
            (source.name, source.earliest_s) for source in cell.reaching()
            if source.way != "place" and source.id not in screened and source.id not in contact]
    observed = hostiles(facts)
    close = strikers(observed)
    return ([(str(mob.get("name") or "creature"), 0.0) for mob in close]
            + [(m["name"], None) for m in observed if m not in close and direct_shooter(m)])


def active_reach(facts: Mapping[str, Any]) -> bool:
    # Exposure describes possible reach. Only discard sources the decision
    # frame positively identifies as idle. Unmatched sources stay dangerous.
    from minebot.app import act_frame

    # The native flight measurement can be newer than the cached exposure grid.
    # Only projected intersections with the Body appear in this list.
    if any(isinstance(shot, Mapping) and _number(shot.get("in_ticks"))
           for shot in facts.get("projectiles") or ()):
        return True
    cell = exposure.here(facts)
    if cell is None:
        return bool(reaching_creatures(facts))
    seen, _ = act_frame.mobs(facts)
    if any(mob.threat for mob in seen):
        return True
    idle = {mob.id for mob in seen if mob.id and not mob.threat and mob.reach is not None}
    return any(source.way != "place" and source.id not in idle for source in cell.reaching())


def calm(facts: Mapping[str, Any], since_s: float | None = None) -> bool:
    """Protection may hand the Body on: no harm since its act ended
    ``since_s`` seconds ago (none now, when not given; a fall in health
    during the act is the act's own story, said by its result), and no
    active threat can reach the Body. A stale sample (the
    read after it failed) proves no calm."""
    if facts.get("stale") is True:
        return False
    if since_s is None:
        harmed = harm_now(facts)
    else:
        kept = harm_since(facts, since_s)
        harmed = harm_now(kept) or "health_lost_ago_s" in kept or "hurt_source" in kept
    return not harmed and not active_reach(facts)


def harm_since(facts: Mapping[str, Any], since_s: float) -> dict[str, Any]:
    """The facts as calm reads harm since an act ended ``since_s`` seconds ago: a fall in health or a landed hit
    from before then is the act's own story and is left out, with the baseline it was measured against."""
    lost, hit = facts.get("health_lost_ago_s"), facts.get("hurt_source")
    hit_ago = hit.get("seconds_since_hurt", hit.get("age_s")) if isinstance(hit, Mapping) else None
    left_out = set()
    if not (_number(lost) and lost < since_s):
        left_out.update(("health_lost_ago_s", "health_before"))
    if not (_number(hit_ago) and hit_ago < since_s):
        left_out.add("hurt_source")
    return {key: value for key, value in facts.items() if key not in left_out}


def harm_state_sentence(facts: Mapping[str, Any]) -> str:
    """The harm the Body is in, said where the Body is handed on: whether it
    is being harmed now and by what."""
    why = [f"it is {words}" for words in harmed_in(facts) if not words.startswith("with")]
    if air_falling(facts):
        why.append(f"its head is under water and its air is {facts['oxygen']:.0f} of {AIR_FULL}")
    ago = facts.get("health_lost_ago_s")
    if _health_falling(facts):
        why.append(f"it lost health {_seconds_words(ago)} ago" if _number(ago) and ago >= 1 else "it was just hurt")
    source = facts.get("hurt_source")
    if _hit_landed(facts) and isinstance(source, Mapping) and source.get("name"):
        why.append(f"the {source['name']} hit it")
    instinct = facts.get("instinct")
    if isinstance(instinct, Mapping) and instinct.get("active") in _INSTINCT_WORDS:
        why.append(f"it is getting {_INSTINCT_WORDS[instinct['active']]} by itself")
    if why:
        said = "The Body is being harmed now: " + "; ".join(why) + "."
    elif harm_now(facts):
        said = "The Body is being harmed now."
    else:
        kept = facts.get("health_kept_s")
        said = ("The Body is not being harmed now" + (f": it has lost no health in the last {_seconds_words(kept)}"
                                                       if _number(kept) and kept >= 1 else "") + ".")
    return said


def body_during(before: Mapping[str, Any] | None, after: Mapping[str, Any] | None,
                lowest: float | None = None) -> dict[str, Any] | None:
    """What happened to the Body while one action ran, from the facts as it
    started and as it ended: health and air from start to end (and the lowest
    health seen between), and the harm it ended in. A run that reported "away"
    while the Body sank and drowned said nothing of either."""
    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        return None
    during: dict[str, Any] = {}
    then, now = before.get("health"), after.get("health")
    if _number(then) and _number(now):
        during["health"] = [round(float(then), 1), round(float(now), 1)]
        if _number(lowest) and lowest < min(then, now) - HURT_MARGIN:
            during["lowest_health"] = round(float(lowest), 1)
    then, now = before.get("oxygen"), after.get("oxygen")
    if _number(then) and _number(now) and min(then, now) < AIR_FULL:
        during["air"] = [int(then), int(now)]
    ended = harmed_in(after)
    if ended:
        during["ended"] = ended
    if during and harm_now(after):
        during["harmed_at_end"] = True
    return during or None


def harmed_during(during: Any) -> bool:
    """The Body's own account of an action (body_during) says it was harmed: its health or air fell, or it
    was still being harmed as the action ended."""
    if not isinstance(during, Mapping):
        return False
    health, air = during.get("health"), during.get("air")
    return (_number(during.get("lowest_health")) or during.get("harmed_at_end") is True
            or (isinstance(health, (list, tuple)) and len(health) == 2 and health[1] < health[0] - HURT_MARGIN)
            or (isinstance(air, (list, tuple)) and len(air) == 2 and air[1] < air[0]))


def body_during_words(during: Any) -> str:
    """The Body's own account of an action (body_during), said after the result."""
    if not isinstance(during, Mapping):
        return ""
    said = []
    health = during.get("health")
    if isinstance(health, (list, tuple)) and len(health) == 2:
        lowest = during.get("lowest_health")
        said.append(f"health {health[0]:g}→{health[1]:g}" + (f" (lowest {lowest:g})" if _number(lowest) else ""))
    air = during.get("air")
    if isinstance(air, (list, tuple)) and len(air) == 2:
        said.append(f"air {air[0]}→{air[1]}")
    words = " While it ran: " + ", ".join(said) + "." if said else ""
    ended = during.get("ended")
    if isinstance(ended, (list, tuple)) and ended:
        words += " It ended " + " and ".join(str(item) for item in ended) + "."
    elif during.get("harmed_at_end") is True:
        words += " The Body was still being harmed as it ended."
    return words


def _drop_words(direction: str, drop: Mapping[str, Any]) -> str | None:
    if drop.get("void") is True:
        return f"{direction}, nothing below down to the bottom of the world"
    depth = drop.get("depth")
    if isinstance(depth, (int, float)) and not isinstance(depth, bool):
        return f"{direction}, {depth:g} blocks down"
    return None


def drops_beside_sentence(facts: Mapping[str, Any]) -> str | None:
    """The edge the Body stands at, as a player sees it (Body fact
    ``drops_beside``): each side where the ground falls away far enough to
    take health. Pushed at a platform's edge, the Body went over it while
    no frame said the edge was there."""
    drops = facts.get("drops_beside")
    if not isinstance(drops, (list, tuple)):
        return None
    said = [words for drop in drops if isinstance(drop, Mapping) and drop.get("direction") in STEP_DIRECTIONS
            for words in [_drop_words(str(drop["direction"]), drop)] if words]
    if not said:
        return None
    # No step ray (Body fact ``steps``): no walk from here reaches two cells.
    hemmed = " No way on foot from here goes two blocks." if facts.get("steps") == [] else ""
    return "The ground falls away beside the Body: " + "; ".join(said) + "." + hemmed


# How long after the Body's own reflex ended it is still said in the frames.
INSTINCT_SAID_S = 10.0
# What each of the Body's instincts (Body fact ``instinct``) gets it, said after "got".
_INSTINCT_WORDS = {
    "dig_out": "out of the blocks it was inside",
    "leave_lava": "out of the lava",
    "leave_hurt": "out of a place that takes health",
    "surface": "its head out of the water for air",
    "cushion": "ready to break a fall",
    "avert_blow": "out of the way of a blow that would kill it",
}


def instinct_sentence(facts: Mapping[str, Any]) -> str | None:
    """The Body's own reflex, said while it runs and for ten seconds after:
    it moves the Body with no option chosen, by itself, like a player
    stepping out of a fire."""
    fact = facts.get("instinct")
    if not isinstance(fact, Mapping):
        return None
    active = fact.get("active")
    if active in _INSTINCT_WORDS:
        if active == "cushion":
            response = ("The Body threw an ender pearl to break the fall. Awaiting landing."
                        if fact.get("act") == "throw_pearl" else "The Body is trying to break a lethal fall.")
        elif active == "leave_hurt" and (facts.get("hurting_place") or {}).get("imminent") is True:
            response = "The Body is stepping out of the lava's path by itself."
        elif active == "avert_blow" and fact.get("act") == "shield":
            response = "The Body is using its shield against a potentially lethal blow."
            if fact.get("guarding_command"):
                response += " The walk is still active under guard."
        else:
            response = f"The Body is getting {_INSTINCT_WORDS[active]} by itself."
        if fact.get("paused_command") and _number(fact.get("held_ms")):
            response += (f" {fact['paused_command']} paused. Survival responses have held it"
                         f" for {fact['held_ms'] / 1000:.1f}s total.")
        return response
    last = fact.get("last")
    if not isinstance(last, Mapping) or last.get("kind") not in _INSTINCT_WORDS:
        return None
    ago = last.get("ago_ticks")
    if not isinstance(ago, (int, float)) or isinstance(ago, bool) or ago / 20 > INSTINCT_SAID_S:
        return None
    what, seconds = _INSTINCT_WORDS[last["kind"]], round(ago / 20)
    when = "just now" if seconds < 1 else f"{seconds} second{'' if seconds == 1 else 's'} ago"
    outcome = last.get("outcome")
    if last["kind"] == "cushion" or (last["kind"] == "avert_blow" and outcome == "cleared"):
        # The estimate changed. This is neither a confirmed block nor a landing.
        report = f"The Body ended its defensive response {when}."
        during = last.get("averted")
        if last["kind"] == "cushion":
            acts = during.get("acts") if isinstance(during, Mapping) else None
            report = (f"The Body threw an ender pearl to break a fall {when}."
                      if isinstance(acts, Mapping) and acts.get("throw_pearl")
                      else f"The Body tried to break a fall {when}.")
        if isinstance(during, Mapping):
            before, after = during.get("health_before"), during.get("health_after")
            if _number(before) and _number(after):
                report += f" HP during it: {before:g} to {after:g}."
        if facts.get("on_ground") is False:
            report += " Currently off the ground."
        return report
    if outcome in {"cleared", "left_fluid"}:
        return f"The Body by itself got {what} {when}."
    if outcome == "no_way_out":
        return f"The Body tried by itself to get {what} {when} and found no way."
    ticks = last.get("ticks")
    if outcome == "timed_out" and isinstance(ticks, (int, float)) and not isinstance(ticks, bool):
        return f"The Body tried by itself for {round(ticks / 20)} seconds to get {what}, {when}, and did not."
    return None


def hurt_here_sentence(hurt: Mapping[str, Any], health: Any = None) -> str:
    """Said as a place, not as a kind of danger: the dragon's breath is one of
    many things a place can hold.
    With the health it took, said as numbers and the time the Body's health
    lasts at that rate: an Agent that guessed "a few health a second" stayed
    in a place that took six a second."""
    times = hurt["times"]
    seconds = hurt.get("seconds")
    span = f" in the last {round(seconds)} seconds" if isinstance(seconds, (int, float)) else ""
    sentence = (f"The place where the Body stands is taking its health: hurt {times} "
                f"time{'' if times == 1 else 's'} here{span}, not by a mob's blow.")
    lost, rate, most = hurt.get("health_lost"), hurt.get("health_lost_per_second"), hurt.get("most_at_once")
    if not all(_number(value) for value in (lost, rate, most)) or lost <= 0:
        return sentence
    sentence += f" It took {lost:g} health here, {rate:g} a second, at most {most:g} at once."
    if _number(health) and rate > 0:
        left = max(1, round(health / rate))
        sentence += (f" The Body has {body_health_text(health)} health: at this rate that is gone in about "
                     f"{left} second{'' if left == 1 else 's'}.")
    return sentence


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def body_fall_sentence(fall: Mapping[str, Any], health: Any) -> str:
    """Use the measured landing and the same cost in ordinary and encounter frames."""
    sentence = fall_sentence(fall).replace("The bot is", "The Body is")
    if _number(fall.get("fallen")):
        sentence += f" It has fallen {fall['fallen']:g} blocks so far."
    harm = fall_harm(fall)
    if harm is not None and _number(health):
        total = float(fall.get("fallen") or 0) + float(fall["ground_below"])
        sentence += (f" Landing on {str(fall['lands_on']).replace('_', ' ')} from {total:g} blocks takes about"
                     f" {harm} health; the Body has {body_health_text(health)}.")
    return sentence


def fall_sentence(fall: Mapping[str, Any]) -> str:
    """The Body's fall said where it ends, read along the Body's own motion
    (Body fact ``fall``): on what and how much further down, or nothing under
    its way to the bottom of the world. Said as what lay straight below, a
    Body thrown out over the void was offered water for the ground it left."""
    if fall.get("void_below"):
        return "The bot is falling into the void: nothing lies under its way down to the bottom of the world."
    below, lands = fall.get("ground_below"), fall.get("lands_on")
    if isinstance(below, (int, float)) and lands:
        where = f"in {lands}" if lands == "water" or fall.get("into_liquid") else "on " + str(lands).replace("_", " ")
        return f"The bot is falling; its fall ends {where} {below:g} blocks further down."
    return "The bot is falling."


_REJECTED_WORDS = {
    "no_floor_beside_path": "a drop or no floor beside the way",
    "hurting_place": "a place that takes health",
    "toward_another_mob": "toward another hostile mob",
    "nearer_the_threat": "nearer the {what}",
}


def _no_safe_point_words(result: Mapping[str, Any]) -> str:
    """Say a dodge that found no step in words: the code alone was chosen
    again and again in a row."""
    if result.get("reason") != "dodge_no_safe_point":
        return ""
    for field in ("summary", "metrics"):
        details = result.get(field)
        if not isinstance(details, Mapping) or "rejected_cells" not in details:
            continue
        what = str(details.get("threat_kind") or "threat").removeprefix("minecraft:").replace("_", " ")
        reach = details.get("step_reach") or 4
        cells = int(details.get("level_step_cells") or 0)
        rejected = details.get("rejected_cells") if isinstance(details.get("rejected_cells"), Mapping) else {}
        reasons = [f"{count} {_REJECTED_WORDS.get(key, key.replace('_', ' ')).format(what=what)}"
                   for key, count in rejected.items() if isinstance(count, int) and count > 0]
        if cells == 0:
            found = f"no level ground to step onto within {reach} blocks"
        else:
            found = (f"none of the {cells} level cells within {reach} blocks was a safe step away from the "
                     f"{what} ({', '.join(reasons)})")
        return f" The Body did not move: {found}."
    return ""


def _found_words(result: Mapping[str, Any]) -> str:
    """What a search found and where. Said only "ended normally", an
    explore_for that saw a cow at once was run again and again within
    seconds, the Body never moving, for the intent "cows approached"."""
    for field in ("summary", "metrics"):
        details = result.get(field)
        match = details.get("match") if isinstance(details, Mapping) else None
        if not isinstance(match, Mapping):
            continue
        distance = match.get("distance")
        pos = _cell(match.get("pos"))
        words = (str(match.get("name") or "target").replace("_", " ")
                 + (f" {float(distance):.0f} blocks away" if isinstance(distance, (int, float)) else "")
                 + (f" at {pos}" if pos else ""))
        explore = details.get("explore") if isinstance(details.get("explore"), Mapping) else {}
        walked = explore.get("walked")
        stayed = " The Body did not move." if isinstance(walked, (int, float)) and walked < 1.0 else ""
        return f" It found {words}.{stayed}"
    return ""


# The armour slots equip_item names as its target.
_WORN_SLOTS = {"head", "chest", "legs", "feet"}


def _result_detail(result: Mapping[str, Any], key: str) -> Any:
    for field in ("summary", "metrics"):
        details = result.get(field)
        if isinstance(details, Mapping) and details.get(key) not in (None, ""):
            return details[key]
    return None


def _no_work_words(result: Mapping[str, Any]) -> str:
    """What was already so when a call that ended normally reports, in its
    own counts, that it did no work.  Only counts that cannot mean anything
    else are read: a seal whose shell needed no block (every cell already
    solid, so none was placed), and not one that first walked out of water.
    A sealed cell was sealed again every second by the protective default and
    by plans, each said as "ended normally", like real work."""
    if result.get("success") is not True or result.get("reason") != "shelter_sealed":
        return ""
    needed = _result_detail(result, "blocks_needed")
    if type(needed) is int and needed == 0 and _result_detail(result, "walked_out_of_water_to") is None:
        return "the cell around the Body was already sealed; no block was placed"
    return ""


def _unchanged_words(result: Mapping[str, Any]) -> str:
    """What was already so when a call that ended normally changed nothing.

    The Body's own answer says it ("already_...") or its own counts show no
    work (``_no_work_words``). Said only "ended normally", an equip of the
    chestplate already worn read like real work and was chosen again and again."""
    if result.get("success") is not True:
        return ""
    reason = str(result.get("reason") or "")
    if reason == "already_equipped":
        item = str(_result_detail(result, "item") or "item").removeprefix("minecraft:")
        target = str(_result_detail(result, "target") or "").lower()
        if target in _WORN_SLOTS:
            return f"the {item} was already worn"
        if target in {"offhand", "off_hand"}:
            return f"the {item} was already in the off hand"
        if target in {"hand", "mainhand", "main_hand"}:
            return f"the {item} was already in the main hand"
        return f"the {item} was already equipped"
    if reason.startswith("already_"):
        return f"the Body reported it was {reason.replace('_', ' ')}"
    no_work = _no_work_words(result)
    return no_work


def changed_nothing_said_once(judged: str, latest: str, call: str) -> bool:
    """Two endings of the same call that differ only in whether it changed
    nothing: the one written with the Body read before the call knows it."""
    if not call:
        return False
    forms = (f"{call} has ended normally", f"{call} changed nothing:")
    return (judged.startswith(forms) and latest.startswith(forms)
            and judged.startswith(forms[1]) != latest.startswith(forms[1]))


def melee_outcome(metrics: Mapping[str, Any]) -> str:
    """A terminal measurement, independent of the current target and tactical choice."""
    distance, reach = metrics.get("target_distance"), metrics.get("max_range", metrics.get("attack_range"))
    parts = []
    if _number(distance):
        parts.append(f"at {distance:g} blocks" + (f" (reach {reach:g})" if _number(reach) else ""))
        rise = metrics.get("target_rise")
        if _number(rise) and rise:
            parts.append(f"target {abs(rise):g} blocks {'above' if rise > 0 else 'below'}")
    swings = metrics.get("attacks")
    # A swing total across a retarget cannot be attributed to the last victim.
    if type(swings) is int and (swings == 0 or metrics.get("persistent_target") is True):
        parts.append(f"{swings} swing{'s' if swings != 1 else ''}")
    start, end = metrics.get("target_initial_health"), metrics.get("target_health")
    if _number(start) and _number(end):
        parts.append(f"target HP {start:g} to {end:g}" if start != end else f"target HP unchanged at {end:g}")
    if not parts:
        return ""
    return ("" if _number(distance) else "with ") + ", ".join(parts)


def protection_backtrack(history: Any) -> str:
    """Show revisited endpoints within this handoff. Stays and gaps are not returns."""
    if not isinstance(history, (tuple, list)):
        return ""
    cells = []
    for entry in history:
        body = entry.get("body") if isinstance(entry, Mapping) else None
        cell = _cell(body.get("position")) if isinstance(body, Mapping) else None
        if cell is None:
            cells.clear()
        elif not cells or cells[-1] != cell:
            cells.append(cell)
    if len(cells) < 3 or cells[-1] not in cells[:-1]:
        return ""
    return "Recent protection end cells: " + " → ".join(map(str, cells)) + "."


def guard_history(history: Any, facts: Mapping[str, Any]) -> str:
    """Consecutive completed guards ending at these feet, including idle protection."""
    cell = _block(facts.get("position", facts.get("pos")))
    if not cell or not isinstance(history, list):
        return ""
    count = hits = elapsed = 0
    for entry in reversed(history):
        result = entry.get("result") or {}
        summary = result.get("summary") or {}
        if (result.get("reason") != "shield_duration_elapsed" or
                _block((entry.get("body") or {}).get("position")) != cell or
                not _number(summary.get("hits_blocked")) or not _number(summary.get("elapsed_ms"))):
            break
        count += 1
        hits += summary["hits_blocked"]
        elapsed += summary["elapsed_ms"]
    if not count:
        return ""
    subject = "Last guard" if count == 1 else f"Last {count} consecutive guards"
    return f"{subject} ended here. Time spent guarding {elapsed / 1000:.1f} s. Hits blocked {hits}."


def protection_receipt(tool: str, result: Mapping[str, Any]) -> str:
    """One observed ending for both readers, without arguments or a verdict on the plan."""
    why = result.get("reason")
    if tool == "__reflex_hold" and why == "harm_ended" and result.get("success") is True:
        during = (result.get("metrics") or {}).get(BODY_DURING)
        return ("Hold ended. No current harm detected at the check." + body_during_words(during))[:200]
    if tool == "move_away" and why == "legs_walked":
        moved = _result_detail(result, "moved_blocks")
        amount = f" {moved:g} blocks" if _number(moved) else ""
        during = (result.get("metrics") or {}).get(BODY_DURING)
        return (f"Retreat moved the Body{amount}. Escape not confirmed." + body_during_words(during))[:200]
    label = tool.replace("_", " ").strip()
    if result.get("success") is True and isinstance(why, str) and re.fullmatch(r"[a-z_]+", why):
        label += f" ({why.replace('_', ' ')})"
    return result_sentence(label, result)[:200]


def composition_step_words(step: Mapping[str, Any]) -> str:
    target = (f" ({step['stands']} alternative stands)" if step.get("stands") else
              f" at {step['pos']}" if step.get("pos") else "")
    stall = ""
    if step.get("stalled_at"):
        stall = f" Stalled at {step['stalled_at']} ({step.get('stalled_mode') or 'swim'})."
        if step.get("entered_water") is not None:
            stall += " Entered water." if step["entered_water"] else " Did not enter water."
    action = "walk" if step["tool"] == "__approach_any" else step["tool"]
    return (f"Last step in {step['phase']}: {action}{target} "
            f"{'succeeded' if step['ok'] else 'failed'} ({step['reason']}).{stall}")


def result_sentence(call: str, result: Mapping[str, Any] | None) -> str:
    """Say how the call ended, then what happened to the Body while it ran
    (body_during, carried in the result's metrics)."""
    result = result if isinstance(result, Mapping) else {}
    metrics = result.get("metrics") if isinstance(result.get("metrics"), Mapping) else {}
    effect = _result_detail(result, "melee_outcome")
    melee = f" Melee ended {effect}." if isinstance(effect, str) and effect else ""
    return _ending_sentence(call, result) + melee + body_during_words(metrics.get(BODY_DURING))


# Where a result carries what happened to the Body while the action ran.
BODY_DURING = "body_during"


def _ending_sentence(call: str, result: Mapping[str, Any]) -> str:
    """Say how the call ended.  Success is "ended normally", or "changed
    nothing" with what was already so (``_unchanged_words``): whether the
    intent is met is for Decision to read from the inventory and the intent."""
    dodge_words = ""
    for field in ("summary", "metrics"):
        details = result.get(field)
        if not isinstance(details, Mapping) or not details.get("threat_kind"):
            continue
        pos, distance = _point(details.get("final_pos")), details.get("final_distance")
        if pos is not None and isinstance(distance, (int, float)):
            what = str(details["threat_kind"]).removeprefix("minecraft:").replace("_", " ")
            where = "" if details.get("threat_observed") else "last observed position of the "
            dodge_words = f" The Body is at {list(pos)}; the {where}{what} is {distance:.2f} blocks away."
            if details.get("outside_reach_margin") is False:
                dodge_words += " It is still within the threat's attack reach plus margin."
        break
    moved = _result_detail(result, "moved_blocks")
    if isinstance(moved, (int, float)) and not isinstance(moved, bool):
        dodge_words += f" The Body moved {moved:g} blocks."
    if result.get("success") is True:
        if result.get("reason") == "entered_portal":
            return f"{call} has ended normally: the Body went into the portal."
        if result.get("reason") == "standing_in_portal":
            return f"{call} has ended normally: the Body is standing in the portal."
        still = _unchanged_words(result)
        if still:
            return f"{call} changed nothing: {still}." + dodge_words + _found_words(result)
        return f"{call} has ended normally." + dodge_words + _found_words(result)
    sentence = f"{call} has ended. It reported failure: {result.get('reason') or 'no reason given'}."
    sentence += failure_words(result)
    sentence += dodge_words
    for field in ("summary", "metrics"):
        details = result.get(field)
        landed = _cell(details.get("arrow_landed")) if isinstance(details, Mapping) else None
        if landed:
            block = details.get("arrow_landed_block")
            what = str(block).replace("_", " ") if isinstance(block, str) and block else "block"
            predicted = _predicted_point(details.get("predicted_target_pos"))
            if result.get("reason") == "missed" and predicted is not None:
                sentence += f" The target was predicted to be at {predicted}; the arrow struck the {what} at {landed}."
            else:
                sentence += f" The arrow struck the {what} at {landed}."
            break
        fall = details.get("fall") if isinstance(details, Mapping) else None
        if isinstance(fall, Mapping):
            sentence += " " + fall_sentence(fall)
            break
        hurt = hurt_here(details) if isinstance(details, Mapping) else None
        if hurt is not None:
            sentence += " The Body is still losing health where it stands: " + hurt_here_sentence(hurt, details.get("health"))
            break
    # The native perception result already records its scope and observation
    # count. Preserve that fact after the Agent projector moves it to summary;
    # it does not establish that the target is absent from the whole world.
    for field in ("summary", "metrics"):
        details = result.get(field)
        if not isinstance(details, Mapping):
            continue
        count, radius = details.get("entities_observed"), details.get("search_radius")
        observed = type(count) is int and type(radius) in (int, float)
        near = details.get("nearest_hostile")
        held = isinstance(near, Mapping) and near.get("name") and isinstance(near.get("dist"), (int, float))
        if observed:
            scope = details.get("scope")
            what = "hostiles" if scope == "nearbyHostiles" else (
                "matching entities" if scope == "nearbyEntities" and details.get("requested_target") else "entities")
            sentence += f" The tool observed {count} {what} within {radius:g} blocks."
            if details.get("search_interrupted") and details.get("deciding_fact"):
                sentence += " " + details["deciding_fact"]
        if held:
            sentence += f" The nearest hostile mob, {near['name']}, is {_blocks(near['dist'])} blocks away."
        if observed or held:
            return sentence
    return sentence


def failure_words(result: Mapping[str, Any]) -> str:
    """What a failed result says beyond its reason: the route, range, shot and gaze facts."""
    fact = _result_detail(result, "deciding_fact")
    melee = (" " + fact.removeprefix(f"{result.get('reason')}. ")
             if _result_detail(result, "event") == "engageDone" and isinstance(fact, str) else "")
    return (_no_safe_point_words(result) + _route_words(result) + _range_words(result) + _struck_words(result)
            + _clear_shot_words(result) + _stare_words(result) + melee)


def _struck_words(result: Mapping[str, Any]) -> str:
    """A shot given up because a mob within reach struck the Body while it drew."""
    if result.get("reason") != "struck_in_reach":
        return ""
    for field in ("summary", "metrics"):
        details = result.get(field)
        struck = details.get("struck_by") if isinstance(details, Mapping) else None
        if isinstance(struck, Mapping):
            name = struck.get("name") or str(struck.get("type") or "mob").replace("_", " ")
            distance = struck.get("distance")
            at = (f" at {_blocks(distance)} blocks" if isinstance(distance, (int, float))
                  and not isinstance(distance, bool) else "")
            return f" The {name}{at} struck the Body while it drew the bow."
    return " A mob struck the Body while it drew the bow."


def _same_run_words(same: Mapping[str, Any]) -> str:
    """What the tries of one run of identical failures left as it was: other
    calls between them, the latest try's own facts, and across the tries how
    far the Body moved, how far the target was and the health first and now."""
    between = " Other calls ran between them." if same.get("between") else ""
    across = []
    moved = same.get("moved")
    if isinstance(moved, (int, float)):
        across.append(f"the Body moved at most {moved:.1f} blocks")
    near, far = same.get("near"), same.get("far")
    if isinstance(near, (int, float)) and isinstance(far, (int, float)):
        across.append(f"the target was {near:.1f} blocks away" if round(near, 1) == round(far, 1)
                      else f"the target was {near:.1f} to {far:.1f} blocks away")
    first, now = same.get("first_health"), same.get("health")
    if isinstance(first, (int, float)) and isinstance(now, (int, float)):
        across.append(f"health went from {round(first, 1):g} to {round(now, 1):g}")
    said = ""
    if across:
        listed = across[0] if len(across) == 1 else ", ".join(across[:-1]) + ", and " + across[-1]
        said = f" Across those tries {listed}."
    return between + str(same.get("words") or "") + said


def same_failure_sentence(same: Mapping[str, Any]) -> str:
    """The call an option issues has ended with the same failure again and
    again, on the Body as it is now (fact ``same_failure``)."""
    if same["count"] == 1:
        return f"The last attempt failed: {same['reason']}." + str(same.get("words") or "")
    return f"The last {same['count']} tries of it each ended in failure: {same['reason']}." + _same_run_words(same)


def same_failure_note(call: str, same: Mapping[str, Any]) -> str:
    """The Agent's wake on a run of identical failures of actions Decision started."""
    row = "" if same.get("between") else " in a row"
    return (f"Decision has started {call} {same['count']} times{row}, and each try ended in failure: "
            f"{same['reason']}." + _same_run_words(same))


def with_same_failure(options: dict[str, str], facts: Mapping[str, Any]) -> dict[str, str]:
    """Each option whose call keeps ending with the same failure says so. Each
    frame alone read as the first try: an engage on an enderman behind a
    barrier was chosen again and again, each ending no_line_of_sight. A frame
    recorded with one run holds it alone, not in a list."""
    runs = facts.get("same_failure")
    for same in [runs] if isinstance(runs, Mapping) else runs if isinstance(runs, list) else ():
        for key in same.get("choices") or ():
            if key in options:
                text = options[key].rstrip()
                options[key] = f"{text}{'' if text.endswith(('.', '!', '?')) else '.'} {same_failure_sentence(same)}"
    return options


def _range_words(result: Mapping[str, Any]) -> str:
    """A shot refused for range says how far the target was: the Body no
    longer walks toward it, so closing in is the caller's choice.  A fight
    whose walk ended short of the target says the same, and what blocks the
    view when it is close: without it a fight stood beside a spider with no
    swing."""
    if result.get("reason") not in {"timeout", "deadline_exceeded", "preempted", "out_of_range", "no_line_of_sight",
                                    "target_out_of_reach", "struck_out_of_reach", "no_route_found", "none_within",
                                    "struck_in_reach", "not_reachable_without_breaking"}:
        return ""
    for field in ("summary", "metrics"):
        details = result.get(field)
        if not isinstance(details, Mapping):
            continue
        distance, reach = details.get("target_distance"), details.get("max_range")
        if isinstance(distance, (int, float)) and not isinstance(distance, bool):
            # Melee reach is measured to the hitbox. Keep sub-block gaps in
            # reach and sight reports, including interrupted engagements.
            measured = distance if "attacks" in details else round(distance)
            words = f" The target is {measured:g} blocks away"
            if isinstance(reach, (int, float)) and not isinstance(reach, bool):
                words += f"; the call allowed {reach:g}"
            words += "."
            blocked = details.get("sight_blocked_by")
            cell = _cell(blocked.get("pos")) if isinstance(blocked, Mapping) else None
            if cell:
                what = str(blocked.get("block") or "block").replace("_", " ")
                words += f" The {what} at {cell} is between the Body's eyes and the target."
            blocks = details.get("blocks_to_break")
            if isinstance(blocks, int) and not isinstance(blocks, bool) and blocks > 0:
                words += f" No way reaches it without breaking {blocks} blocks; the call did not allow breaking."
            return words + _clear_from_words(details)
    return ""


def _clear_from_words(details: Mapping[str, Any]) -> str:
    """Where an arrow would reach the target clear, when not from here: the
    Body works it out from the blocks as a player sizes up a shot."""
    cell = _cell(details.get("clear_shot_from"))
    walk = details.get("clear_shot_walk")
    if not cell:
        return ""
    away = f", {walk:.0f} blocks from the Body" if isinstance(walk, (int, float)) and not isinstance(walk, bool) else ""
    return f" From {cell}{away}, an arrow reaches it with no block in the way."


def _stare_words(result: Mapping[str, Any]) -> str:
    """A shot held because its line passed an enderman's eyes says where it
    stands: looking along it would have turned the enderman on the Body."""
    if result.get("reason") != "enderman_in_line":
        return ""
    for field in ("summary", "metrics"):
        details = result.get(field)
        cell = _cell(details.get("enderman_in_line")) if isinstance(details, Mapping) else None
        if cell:
            return (f" The line of the shot passed the eyes of the enderman at {cell}; the Body held the bow off its face"
                    " for three seconds and loosed no arrow, as looking at it would anger it.")
    return ""


def _clear_shot_words(result: Mapping[str, Any]) -> str:
    """A shot not loosed because every arrow from here would strike a block
    first says which block: from the foot of a tall pillar, arrow after arrow
    struck its top edge."""
    if result.get("reason") == "blast_exceeds_budget":
        for key in ("summary", "metrics"):
            details = result.get(key)
            if isinstance(details, Mapping) and _number(cost := details.get("blast_damage")):
                return (f" Held fire. Destroying it from that stand was estimated to cost {cost:g} HP"
                        " with the cover then in place." + _clear_from_words(details))
        return ""
    if result.get("reason") != "no_clear_shot":
        return ""
    if note := _result_detail(result, "blocked_line"):
        return f" {note}"
    for field in ("summary", "metrics"):
        details = result.get(field)
        if isinstance(details, Mapping) and details.get("shot_starts_in_target"):
            return " " + blocked_line(details)
        cell = _cell(details.get("shot_blocked_at")) if isinstance(details, Mapping) else None
        if cell:
            return (f" From where the Body stands, every arrow at it would strike the block at {cell} first; no arrow was loosed."
                    + _clear_from_words(details))
    return " From where the Body stands, every arrow at it would strike a block first; no arrow was loosed."


def _route_words(result: Mapping[str, Any]) -> str:
    """A walk whose pathfinder found no route says so, with the blocks it had to
    build with: in the End arrival cell such walks read only "stopped"."""
    for field in ("summary", "metrics"):
        details = result.get(field)
        route = details.get("route") if isinstance(details, Mapping) else None
        if isinstance(route, Mapping) and route.get("route_found") is False:
            blocks = route.get("placeable_blocks")
            held = f" It carries {blocks} blocks it can place." if type(blocks) is int else ""
            return " The pathfinder found no route to the target." + held
    return ""


def attempt_lines(history: list[Mapping[str, Any]], earlier: int = 0) -> list[str]:
    """Earlier attempts of the same call, oldest first, the current one left out.

    ``history`` holds the recent attempts including the current one; each has
    ``result`` and the ``body`` (position, inventory) seen when it ended.
    """
    if len(history) < 2 and not earlier:
        return []
    now = history[-1].get("body") if history else None
    lines = [f"There were {earlier} earlier attempts before these."] if earlier else []
    for index, attempt in enumerate(history[:-1], start=earlier + 1):
        result = attempt.get("result") if isinstance(attempt.get("result"), Mapping) else {}
        interruption = _interruption(result)
        if interruption:
            lines.extend(interruption_lines([attempt], earlier=index - 1, include_count=False))
            continue
        if result.get("success") is True:
            still = _unchanged_words(result)
            lines.append(f"Attempt {index}: changed nothing: {still}." if still else f"Attempt {index}: ended normally.")
            continue
        same = attempt.get("body") == now
        lines.append(
            f"Attempt {index}: failure: {result.get('reason') or 'no reason given'}; "
            + ("inventory and position unchanged." if same else "inventory or position changed since.")
        )
    return lines


def _interruption(result: Mapping[str, Any]) -> Mapping[str, Any]:
    metrics = result.get("metrics")
    handoff = metrics.get("direct_call_handoff") if isinstance(metrics, Mapping) else None
    if not isinstance(handoff, Mapping):
        handoff = result.get("supervision")
    facts = handoff.get("facts") if isinstance(handoff, Mapping) else None
    return facts if isinstance(facts, Mapping) and facts.get("default_action") else {}


def interruption_lines(history: list[Mapping[str, Any]], earlier: int = 0, *,
                       style: str = "attempts", include_count: bool = True) -> list[str]:
    """All attempts of the suspended work, including the one just stopped.

    Its current attempt is distinct from the protective call's current result.
    No judgement about whether another attempt is worthwhile is added.
    The alternate styles are for the required offline wording comparison.
    """
    lines = [f"There were {earlier} earlier attempts before these."] if earlier and include_count else []
    for index, attempt in enumerate(history, start=earlier + 1):
        result = attempt.get("result") if isinstance(attempt.get("result"), Mapping) else {}
        facts = _interruption(result)
        default = facts.get("default_action") or {}
        tool = default.get("tool")
        if not tool:
            lines.append(f"Attempt {index}: {result_sentence('the original call', result)}")
            continue
        body = attempt.get("body") or {}
        position = _position(body.get("position", body.get("pos")))
        inventory = _inventory(body)
        values = (", ".join(f"{k} {v}" for k, v in inventory.items()) or "empty") if inventory is not None else "not recorded"
        protective_result = default.get("result")
        protective_result = protective_result if isinstance(protective_result, Mapping) else {}
        reason = result.get("reason") or "no reason given"
        if style == "events":
            prefix = f"On attempt {index}, Decision stopped the original work ({reason}) and the Body ran {tool}()."
        elif style == "outcomes":
            prefix = f"Attempt {index} of the original work returned {reason}; the Body switched to {tool}()."
        else:
            prefix = f"Attempt {index}: the original work was interrupted for {tool}() ({reason})."
        if protective_result:
            prefix += " " + result_sentence(f"{tool}()", protective_result)
        lines.append(prefix + f" Inventory at interruption: {values}. Position: {position or 'not recorded'}.")
    return lines


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")

def _running_build(params: Mapping[str, Any] | None, facts: Mapping[str, Any]) -> str | None:
    """The requested footprint and step receipts. Only the final read checks the whole build."""
    from minebot.app.body_constraints import foot_cell

    cells = (params or {}).get("cells")
    if not isinstance(cells, (list, tuple)) or not cells:
        return None
    points = [foot_cell(c.get("pos")) for c in cells if isinstance(c, Mapping)]
    if len(points) != len(cells) or None in points:
        return None
    low = [min(axis) for axis in zip(*points)]
    high = [max(axis) for axis in zip(*points)]
    kinds = list(dict.fromkeys(str(c.get("block", "?")) for c in cells))
    blocks = ", ".join(kinds[:4]) + (", ..." if len(kinds) > 4 else "")
    text = f"build_cells requests {len(cells)} cells ({blocks}) within {low} to {high}."
    feet = foot_cell(facts.get("position"))
    if feet and any(v < a or v > b for v, a, b in zip(feet, low, high)):
        text += f" Feet {list(feet)} outside these bounds."
    build = facts.get("construction") or {}
    counts = build.get("step_outcomes")
    if counts and build.get("expected_cells") == len(cells):
        text += " Steps so far " + ", ".join(f"{n} {k}" for k, n in counts.items()) + "."
        text += f" Last {build['last_outcome']} at {build['last_cell']}."
        if build.get("failed_cell"):
            text += f" {build['failure']} at {build['failed_cell']}."
        text += " Final check pending."
    return text


def walk_observation(tool: str, params: Mapping[str, Any] | None, facts: Mapping[str, Any]) -> str:
    """The current leg's sampled displacement. A detour can increase straight-line distance."""
    if tool not in ("move_to", "explore_for") or facts.get("stale") or facts.get("missing"):
        return ""
    start = _block(facts.get("start_position"))
    now = _block(facts.get("position", facts.get("pos")))
    dim = facts.get("start_dimension")
    if not start or not now or not dim or dim != facts.get("dimension"):
        return ""
    words = f"Foot cells {list(start)} → {list(now)}"
    surface = facts.get("surface")
    if isinstance(surface, Mapping) and surface.get("terrain_access") is False:
        height = surface.get("height_from_ground")
        if _number(height) and height > 1 and surface.get("ground_y") == now[1] - height:
            words += f", {height} blocks above nearby ground without confirmed terrain access"
    if tool == "move_to" and params and not params.get("through_portal"):
        pos = _block(params.get("pos"))
        xz = (pos[0], pos[2]) if pos else params.get("xz")
        if isinstance(xz, (list, tuple)) and len(xz) == 2 and all(_number(v) and math.isfinite(v) for v in xz):
            x, z = map(math.floor, xz)
            was, left = (math.hypot(p[0] - x, p[2] - z) for p in (start, now))
            words += f", horizontal distance to [{x}, {z}] {was:.1f} → {left:.1f} blocks"
    return words


def work_effects(facts: Mapping[str, Any], params: Mapping[str, Any] | None,
                 result: Mapping[str, Any] | None = None) -> str:
    """Keep stock, changes since the first complete sample, and verified work distinct."""
    parts = []
    if not (facts.get("missing") or facts.get("stale")):
        bag, delta = _inventory(facts), facts.get("inventory_delta")
        item = (params or {}).get("item")
        if isinstance(item, str) and bag is not None:
            name = item.removeprefix("minecraft:")
            count = guards.counted_items(name, bag)
            if facts.get("inventory_complete") is True and facts.get("inventory_includes_selected") is not False:
                parts.append(f"Carried now: {name} {count}.")
            elif count:
                parts.append(f"Carried now: {name} at least {count}.")
        if (facts.get("inventory_complete") is True and facts.get("inventory_includes_selected") is not False
                and isinstance(delta, Mapping)):
            changed = [f"{k} {n:+d}" for k, n in delta.items() if type(n) is int and n]
            if changed:
                parts.append("Net bag change since first full sample: " + ", ".join(changed) + ".")
            elif item:
                parts.append("No net bag change since first full sample.")
            if facts.get("inventory_delta_omitted"):
                parts.append("Other changes omitted.")
        build = facts.get("construction") or {}
        if _number(build.get("matching_cells")) and _number(build.get("expected_cells")):
            parts.append(f"Latest construction sample: {build['matching_cells']}/{build['expected_cells']} cells match.")
    for source in ("metrics", "summary"):
        metrics = (result or {}).get(source)
        if not isinstance(metrics, Mapping):
            continue
        measured = metrics.get("construction") or metrics
        if isinstance(measured, Mapping) and _number(measured.get("matched_cells")) and _number(measured.get("expected_cells")):
            parts.append(f"Checked after work: {measured['matched_cells']}/{measured['expected_cells']} cells match.")
            if _number(measured.get("newly_matching_cells")):
                parts.append(f"Newly matching: {measured['newly_matching_cells']}.")
            if measured.get("complete") is False:
                parts.append("Some cells unread.")
        if isinstance(metrics.get("receipt"), Mapping) and metrics["receipt"].get("said"):
            parts.append(str(metrics["receipt"]["said"])[:240])
        if _number(metrics.get("collected_total")):
            parts.append(f"Reported collected: {metrics['collected_total']}.")
    return " ".join(dict.fromkeys(parts))


def frame_state(
    *, goal: str, intent: str, tool: str, params: Mapping[str, Any] | None,
    facts: Mapping[str, Any], running: bool, phase: str | None = None,
    elapsed_s: float | None = None, progress_signal: str | None = None,
    since_progress_s: float | None = None, result: Mapping[str, Any] | None = None,
    earlier_attempts: list[str] | None = None,
    interrupted_attempts: list[str] | None = None,
) -> dict[str, Any]:
    """Describe one frame.  Every fact is said once, as a sentence."""
    call = call_text(tool, params)
    state: dict[str, Any] = {
        # Only a task Decision can read: a Chinese goal (the user's words in a
        # direct call, the Agent's in a plan) carries nothing for it and reads
        # as work at odds with the step. In replayed frames a place_block just
        # begun was handed to the Agent far more often with the Chinese task
        # than without it or with it in English.
        "agent_stance": stance_sentence(facts),
        "stance_moved": stance_moved_sentence(facts),
        **({"task": goal} if not _CJK.search(goal or "") else {}),
        # Outcome-shaped Agent words such as "there is a pickaxe in the
        # inventory" are an intention, not an observed inventory fact.
        # This clarification was verified on recorded running frames; keep
        # the separately verified terminal-frame wording unchanged.
        "agent_intent": f"The Agent wants the following result: “{intent}”." if running and intent else intent,
        "agent_rules": agent_rules_sentence(facts),
    }
    inventory = _inventory(facts)
    if inventory is not None:
        state["inventory"] = inventory_words(inventory)
    state["inventory_space"] = inventory_space(facts)
    capacity = transfer_capacity(facts)
    if capacity is not None:
        state["transfer_capacity"] = capacity
    state["main_hand"] = _main_hand(facts)
    state["worn"] = worn_words(facts)
    state["body"] = _body_sentence(facts)
    state["threats"] = _threat_sentence(facts)
    state["exchange"] = exchange_words(facts, fighting=running and tool == 'engage_entity')
    state["animals"] = animals_sentence(facts)
    crops = crops_sentence(facts)
    if crops:
        state["crops"] = crops
    if running:
        build = _running_build(params, facts) if tool == "build_cells" else None
        paused = isinstance(facts.get("instinct"), Mapping) and facts["instinct"].get("active")
        work = build or (f"{call}." if paused else f"{call} is running.")
        if isinstance(elapsed_s, (int, float)):
            work += f" elapsed {elapsed_s:.1f}s."
        if leg := walk_observation(tool, params, facts):
            work += f" {leg}."
        if phase:
            work += f" Phase: {phase}."
        if facts.get("risk_review") and facts.get("inventory_complete") is True:
            delta = facts.get("inventory_delta")
            if isinstance(delta, Mapping):
                changed = [f"{item} {n:+d}" for item, n in delta.items() if type(n) is int and n]
                if changed:
                    work += " Bag change during this call includes " + ", ".join(changed[:4]) + "."
        state["current_work"] = work
        if progress_signal and isinstance(since_progress_s, (int, float)):
            progress = f"last progress event: {progress_signal}, {since_progress_s:.1f}s ago."
        else:
            progress = "no real progress has been observed yet."
        delta = facts.get("inventory_delta")
        if isinstance(delta, Mapping) and delta:
            progress += " inventory changed: " + ", ".join(
                f"{item} {amount:+d}" for item, amount in delta.items() if isinstance(amount, int)
            ) + "."
        state["progress"] = progress
    else:
        state["finished_call"] = result_sentence(call, result)
        if earlier_attempts:
            state["earlier_attempts_of_this_call"] = list(earlier_attempts)
        if interrupted_attempts:
            state["interruptions_of_the_original_work"] = list(interrupted_attempts)
    start = _position(facts.get("start_position"))
    # A result carries the Body's place as the call ended; the sample stream
    # may be one step behind it. A pearl carried the Body into the
    # End, the frame still said the overworld place and no dimension, and
    # Decision chose to throw again from the End platform, into the void.
    ended = {} if running else _ended_state(result)
    now = _position(ended.get("position")) or _position(facts.get("position", facts.get("pos")))
    if start and now:
        state["position"] = f"started at {start}; now at {now}."
    elif now:
        state["position"] = f"now at {now}."
    if movement_sentence(facts):
        state["movement"] = movement_sentence(facts)
    was, here = facts.get("start_dimension"), ended.get("dimension") or facts.get("dimension")
    if isinstance(was, str) and isinstance(here, str) and was and here and was != here:
        state["position"] = (state.get("position", "") + f" The Body is now in {dimension_words(here)}; "
                             f"it was in {dimension_words(was)} when the call started.").strip()
    return {key: value for key, value in state.items() if value not in (None, "")}


def _ended_state(result: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """The Body state a result reports: its position and dimension as the call ended."""
    if not isinstance(result, Mapping):
        return {}
    for field in ("metrics", "summary"):
        details = result.get(field)
        if isinstance(details, Mapping) and ("position" in details or "dimension" in details):
            return details
    return {}


# A result ended from outside (the user, Decision, protection, a preempting
# owner) says nothing about whether the same call can work: it was cut short.
_STOPPED_FROM_OUTSIDE = {"cancel_requested", "cancelled", "preempted", "stopped_by_decision", "turn_cancelled"}


def _block(value: Any) -> tuple[int, int, int] | None:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            return tuple(int(float(v) // 1) for v in value)  # type: ignore[return-value]
        except (TypeError, ValueError):
            return None
    return None


def body_unchanged_by_call(after: Mapping[str, Any] | None, before: Mapping[str, Any] | None = None) -> bool:
    """True only when the facts show the call left the Body as it found it.

    Same block position, same inventory, same item in hand. With no ``before``
    the call's own execution facts are used (start position and inventory
    change). Missing evidence is never read as "unchanged".
    """
    after = after if isinstance(after, Mapping) else {}
    now = _block(after.get("position", after.get("pos")))
    if now is None:
        return False
    if isinstance(before, Mapping):
        if _block(before.get("position", before.get("pos"))) != now:
            return False
        inventories = [_inventory(state) for state in (before, after)]
        if inventories[0] is None or inventories[1] is None or dict(inventories[0]) != dict(inventories[1]):
            return False
        hands = [state.get("selected_item") for state in (before, after)]
        return hands[0] == hands[1]
    delta = after.get("inventory_delta")
    return _block(after.get("start_position")) == now and isinstance(delta, Mapping) and not delta


# How a run ended, in the words an item's account says.
ENDING_WORDS = {"not_completed": "the goal is still open", "needs_agent": "it was handed back to the Agent", "blocked": "it was blocked",
                "put_down": "it was put down for now", "cancelled": "it was cancelled", "failed": "it failed",
                "completed": "it completed", "yielded": "the Agent's own call took the Body",
                "paused": "it was paused",
                "ran_unproven": "every step ran, and nothing written on it (a measure, or a repeat with until) "
                                "could show it done"}
# Stop codes a run's end row may carry, in plain words; a code not listed
# here and not already plain words (Decision's own choices among them, which
# the ending already says) is left out of the account.
STOP_CODE_WORDS = {
    "control_unknown": "who controlled the Body could not be told",
    "death": "the Body died",
    "every_option_failed_and_changed_nothing": "every way it gives failed and nothing changed",
    "decision_unknown_limit": "Decision gave no answer several times in a row",
    "plan_timeout": "its time ran out",
    "node_timeout": "a step's time ran out",
    "wait_timeout": "a wait ran out of time",
    "condition_timeout": "its time ran out while a condition did not hold",
    "condition_unknown": "a condition could not be told",
    "call_cancelled": "a call was cancelled underneath it",
    "no_path": "no path was found",
    "body_critical": "the Body was in danger",
}
_PLAIN_WORDS = re.compile(r"[A-Za-z][A-Za-z ,'-]*")


def stop_words(code: Any) -> str | None:
    """A recorded stop reason as plain words, or None when it is a code with no words."""
    text = str(code or "").strip()
    if not text:
        return None
    for part in (text, *reversed(text.split(":"))):
        if part in STOP_CODE_WORDS:
            return STOP_CODE_WORDS[part]
    return text if " " in text and _PLAIN_WORDS.fullmatch(text) else None


def gained_words(gained: Mapping[str, Any]) -> str:
    """Items gained, "3 raw_iron and 2 cobblestone"; "nothing" when none."""
    parts = [f"{int(count)} {name}" for name, count in gained.items() if isinstance(count, (int, float)) and count > 0]
    if not parts:
        return "nothing"
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" and {parts[-1]}"


def run_account_sentence(account: Mapping[str, Any]) -> str:
    """An item's own account, said after its option: how many times it has
    run with this method, how and when the last run ended, and
    the items those runs brought when they brought some. Items are one kind of
    progress: a run that brought none may have moved its need in the world
    (a mob hurt, a place reached), so "nothing" would say more than the
    inventory knows; ledger.try_fact says gains the same way."""
    runs = int(account.get("runs") or 0)
    how = ENDING_WORDS.get(str(account.get("outcome")), "it ended")
    step = account.get("stopped_at") if isinstance(account.get("stopped_at"), Mapping) else {}
    if step.get("tool"):
        how += f" during {step['tool']}"
    reason = step.get("why") or step.get("result") or account.get("reason")
    why = stop_words(step.get("why")) or stop_words(step.get("result")) or stop_words(account.get("reason")) or reason
    if why:
        how += f" ({str(why).rstrip('.')})"
    ago = f" {_seconds_words(account['ago_s'])} ago" if isinstance(account.get("ago_s"), (int, float)) else ""
    if runs == 1:
        said = f"It has run once with this method, and that run ended{ago}: {how}."
    else:
        said = f"It has run {runs} times with this method; the last run ended{ago}: {how}."
    if tool := account.get("interrupted_tool"):
        said += f" {tool} was interrupted before its receipt."
    if account.get("last_steps") == 0:
        took = account.get("last_s")
        if account.get("last_change") or account.get("interrupted_step"):
            said += " No outer step finished."
            if isinstance(took, (int, float)):
                said += f" The run took {took:.1f} s."
        else:
            said += " That run made no Body step" + (f" and took {took:.1f} s." if isinstance(took, (int, float)) else ".")
    change = account.get("last_change")
    same = account.get("same_place_empty", 0)
    if same > 1:
        said += f" The last {same} runs started and ended at the same position with no net inventory change."
    elif isinstance(change, Mapping):
        if not change:
            if runs > 1 and account.get("gained"):
                said += " Last run: no net inventory change."
        else:
            from minebot.app.ledger import inventory_effects
            spent, brought = inventory_effects(change)
            if spent:
                said += f" Last run spent or lost {spent}."
            if runs > 1 and brought:
                said += f" Last run brought {brought}."
    if account.get("same_ends", 0) > 1:
        said += (f" It ended this way {account['same_ends']} times in the last "
                 f"{_seconds_words(account['same_ends_within_s'])}.")
    if account.get("method_finished"):
        said += " The program ran to its end. This did not establish the final goal."
    if account.get("shooting"):
        said += " " + account["shooting"]
    if account.get("last_read"):
        from minebot.app.ledger import final_read_words
        said += " " + final_read_words(account["last_read"]).strip()
    if report := account.get("report"):
        said += f" Last program report (observations, not a goal check): “{report}”."
    gained = account.get("gained")
    if isinstance(gained, Mapping) and gained_words(gained) != "nothing":
        said += (f" That run brought {gained_words(gained)}." if runs == 1
                 else f" Those runs brought {gained_words(gained)} in all.")
    return said


# Run states an item comes back from to offerable (``ladder_returned``): it
# stalled or failed and what its rules read has changed since, or it was put
# down for now (life_profile.PROJECT_RUN_STATES).
RETURNING_STATES = ("stalled", "failed", "put_down")


def with_last_endings(options: dict[str, str], facts: Mapping[str, Any]) -> dict[str, str]:
    """Each offered item that has run with this method says its
    own account, and which of its steps are not made now because they changed
    nothing last time on the Body as it is (``ladder_withheld``)."""
    accounts = facts.get("ladder_accounts")
    held = facts.get("ladder_withheld")

    def add(key: str, sentence: str) -> None:
        text = options[key].rstrip()
        options[key] = f"{text}{'' if text.endswith(('.', '!', '?')) else '.'} {sentence}"

    from minebot.app.ledger import need_key

    for name, account in (accounts.items() if isinstance(accounts, Mapping) else ()):
        key = need_key(name)
        if key in options and isinstance(account, Mapping) and account.get("runs"):
            add(key, run_account_sentence(account))
    for name, entries in (held.items() if isinstance(held, Mapping) else ()):
        key = need_key(name)
        sentence = withheld_option_sentence(entries) if isinstance(entries, list) else ""
        if key in options and sentence:
            add(key, sentence)
    return options


def _same_attempt_again(result: Mapping[str, Any], unchanged: bool) -> bool:
    """The call ended by itself and nothing about the Body moved: running it
    again is the same attempt. A successful move_to targeting the current
    cell is also a repeat if it leaves the Body unchanged."""
    if not unchanged:
        return False
    metrics = result.get("metrics") if isinstance(result.get("metrics"), Mapping) else {}
    if str(result.get("reason") or "") in _STOPPED_FROM_OUTSIDE or "direct_call_handoff" in metrics:
        return False
    return True


def frame_options(
    *, tool: str, params: Mapping[str, Any] | None, intent: str,
    facts: Mapping[str, Any], running: bool, result: Mapping[str, Any] | None = None,
    next_call: str = "", tree: Mapping[str, str] | None = None, repeat_note: str = "",
    intent_of_plan: bool = False,
    unchanged: bool = False,
) -> dict[str, str]:
    """The concrete things the Body may do next in this frame.

    ``intent_of_plan`` says the step wrote no intent of its own and ``intent``
    is the one of the plan around it. ``unchanged`` says the finished call left
    the Body as it found it (``body_unchanged_by_call``).
    """
    if dead(facts):
        return {}
    call = call_text(tool, params)
    result = result if isinstance(result, Mapping) else {}
    failed = not running and result.get("success") is not True
    stop = "Stop the current action" if running else "Do not repeat it"
    options: dict[str, str] = {}
    if running:
        if intent and intent_of_plan:
            # Said as the plan's words: read as this step's own purpose, a
            # plan that ends in the next step makes the next step look due.
            options["keep_going"] = f"Keep doing the current step, {call}. It is one step of the plan: “{intent}”"
        elif intent:
            options["keep_going"] = f"Keep doing the current work, {call}, for: “{intent}”"
        else:
            options["keep_going"] = f"Keep doing the current work, {call}."
        if tool == "engage_entity":
            options["keep_going"] += target_trade(engaged_mob((tool, params or {}), facts), facts) + air_cost(facts)
    elif not (failed and result.get("canRetry") is False) and (failed or not _same_attempt_again(result, unchanged)):
        options["repeat"] = f"Run the same call again: {call}." + (f" {repeat_note}" if repeat_note else "")
    # After a failed step the plan cannot simply move on: later steps depend on it.
    # While a call runs for an intent, whether the facts already show it is
    # asked as its own question (done_question); the next step follows from
    # that answer, not from an option beside "keep going".
    if not failed and not (running and intent):
        options["next_step"] = (
            f"{stop} and start the next step of the plan: {next_call}." if next_call
            else f"{stop} and report to the Agent that this work is finished."
        )
    for key, text in (tree or {}).items():
        options[str(key)] = str(text)
    if failed:
        options.update(equipment_options(facts, result, call=call))
    options.update(protective_options(facts, stop=stop))
    if failed and next_call:
        # The Agent hears of the failure and may revise or take over at any
        # time; the Body does not stand still waiting for it.
        options["report_and_go_on"] = f"Tell the Agent what went wrong and go on with the next step of the plan: {next_call}."
    options["call_agent"] = f"{stop} and {HANDBACK_CALL}" + handback_words(facts)
    return options


def equipment_candidates(facts: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, str]:
    """Other owned tools of the observed held/broken tool's game category."""
    held = str(facts.get("selected_item") or "").removeprefix("minecraft:")
    source = held
    for details in (result.get("summary"), result.get("metrics")):
        if isinstance(details, Mapping) and isinstance(details.get("broken_item"), str):
            source = details["broken_item"].removeprefix("minecraft:")
            break
    category = next((kind for kind in ("pickaxe", "axe", "shovel", "sword")
                     if source.endswith("_" + kind)), None)
    if category is None:
        return {}
    return {"equip:" + str(item).removeprefix("minecraft:"): str(item)
            for item, count in sorted((_inventory(facts) or {}).items())
            if isinstance(count, (int, float)) and count > 0
            and str(item).endswith("_" + category)
            and str(item).removeprefix("minecraft:") not in {held, source}}


# Result reasons in which the Body reports that its tool was the problem.
TOOL_FAILURE_REASONS = ("tool_broke", "missing_required_tool")


def tool_failed(result: Mapping[str, Any]) -> bool:
    """The result itself says the tool broke or was not the one needed."""
    details = [result] + [d for d in (result.get("summary"), result.get("metrics")) if isinstance(d, Mapping)]
    if any(isinstance(d.get("broken_item"), str) for d in details):
        return True
    reasons = [d.get("reason") for d in details if isinstance(d.get("reason"), str)]
    return any(r in TOOL_FAILURE_REASONS or r.startswith("tool_equip_failed") for r in reasons)


def equipment_options(facts: Mapping[str, Any], result: Mapping[str, Any], *, call: str) -> dict[str, str]:
    """Owned tools of the same category, when a call failed because of its tool.

    Offered for any failure, "equip the stone sword and run the same call
    again" was chosen after a fight ended with its target gone and the sword
    intact, each time, and after a failed move away. Only tool failures count here.
    """
    if result.get("success") is True or not tool_failed(result):
        return {}
    return {key: f"Equip {item} from the inventory and run the same call again: {call}."
            for key, item in equipment_candidates(facts, result).items()}


def equipment_intent(item: str) -> str:
    return f"Hold {item} in the main hand."


def note_ending(streak: Mapping[str, Any] | None, result: Mapping[str, Any], seconds: float) -> dict[str, Any]:
    """The runs of this call in a row that ended alike (each a success, or
    each a failure), with this one: how many, their reasons and how often,
    and the shortest and longest run in seconds."""
    success, reason = result.get("success") is True, str(result.get("reason") or "")
    if not streak or streak.get("success") != success:
        streak = {"success": success, "count": 0, "reasons": {}, "least_s": seconds, "most_s": seconds}
    reasons = dict(streak["reasons"])
    reasons[reason] = reasons.get(reason, 0) + 1
    return {**streak, "count": int(streak["count"]) + 1, "reasons": reasons,
            "least_s": min(float(streak["least_s"]), seconds), "most_s": max(float(streak["most_s"]), seconds)}


def ending_streak_sentence(streak: Mapping[str, Any] | None) -> str:
    """How the same call ended the last times it ran, said on its repeat option."""
    if not streak or int(streak.get("count") or 0) < 2:
        return ""
    least, most = round(float(streak["least_s"])), round(float(streak["most_s"]))
    span = f"{least}" if least == most else f"{least} to {most}"
    ended = "ended normally" if streak.get("success") else "reported failure"
    reasons = sorted(((reason, times) for reason, times in streak["reasons"].items() if reason),
                     key=lambda item: -item[1])
    said = (reasons[0][0] if len(reasons) == 1
            else ", ".join(f"{reason} {times} time{'' if times == 1 else 's'}" for reason, times in reasons))
    return f"The last {int(streak['count'])} runs of this call each {ended} after {span} seconds" + (
        f": {said}." if said else ".")


def _withheld_effect(effect: str) -> str:
    if effect == "failed":
        return "failed last time without changing the Body, and the Body is as it was then"
    return "changed nothing last time and the Body is as it was then"


def withheld_words(call: str, effect: str) -> str:
    """A step the item's step ledger withholds, said as a plain fact."""
    return f"{call.strip()} {_withheld_effect(effect)}"


def withheld_option_sentence(entries: Any) -> str:
    """An offered item's steps its step ledger withholds now, said after its option."""
    said = [withheld_words(str(entry.get("call") or ""), str(entry.get("effect") or ""))
            for entry in entries if isinstance(entry, Mapping) and entry.get("call")]
    if not said:
        return ""
    if len(said) == 1:
        return f"Its step {said[0]}, so that step is not made now."
    return "Its steps " + "; ".join(said) + ", so those steps are not made now."


def settle_item_sentence(item: str) -> str:
    """What a stall or a hand-back of a ladder item asks of the Agent: to
    settle that item itself. Told only why it stalled, the Agent mostly
    started other work and left the item on its ladder as it was, to stall
    and be handed back again. The item stays open meanwhile: the stall is a
    fact on it, and the Body may take it up again or another need."""
    return (f"Settle the item {item} yourself now: change it with update_life_project, remove it, or keep it as "
            "it is and say why. Starting other work does not settle it: it stays on your ladder as it is.")


def water_route(facts: Mapping[str, Any]) -> dict[str, Any] | None:
    return (extinguishing_methods(facts) or {}).get("step_into_water")


def _sampled_water_route(facts: Mapping[str, Any]) -> dict[str, Any] | None:
    """One sampled walk for both the offered choice and its native binding."""
    route = facts.get("water_route")
    if not isinstance(route, Mapping):
        return None
    cells = route.get("cells")
    if (not isinstance(cells, (list, tuple)) or not cells or not all(_cell(cell) for cell in cells)
            or _cell(cells[-1]) != _cell(facts.get("water_to_step_into")) or not _cell(route.get("origin"))
            or not _number(route.get("tick"))):
        return None
    return dict(route)


def fire_options(facts: Mapping[str, Any], text: Callable[[str], str] = str) -> dict[str, str]:
    options = {}
    methods = extinguishing_methods(facts) or {}
    if "put_out_fire" in methods:
        options["put_out_fire"] = text("pour the water bucket at the Body's feet to put out the fire.")
    if route := methods.get("step_into_water"):
        cells = route["cells"]
        seconds = facts.get("water_to_step_into_s")
        cost = f", about {float(seconds):g} seconds" if _number(seconds) else ""
        flow = ("no visible supply, may dry up before arrival" if route.get("unfed") else "flowing water counts")
        options["step_into_water"] = text(f"step into the water at {cells[-1]} ({len(cells)} steps on foot,"
                                          f" next {cells[0]}{cost}) to put out the fire; {flow}.")
    return options


def protective_options(facts: Mapping[str, Any], *, stop: str = "") -> dict[str, str]:
    """One eligibility compiler for work and idle protective tools."""
    options: dict[str, str] = {}
    prefix = f"{stop} and " if stop else ""
    def text(action: str) -> str:
        return prefix + action if prefix else action[0].upper() + action[1:]
    # Out of a block in its cells, out of lava, out of a place that takes
    # health and up to air the Body gets by itself (Body fact ``instinct``):
    # no option here.
    options.update(defensive_options(facts))
    options.update(step_options(facts, text))
    options.update(fire_options(facts, text))

    if pour := cushion_words(facts):
        options["cushion_fall"] = text(pour)
    if scoop_water_offered(facts):
        # Another fall can be landed only with the bucket full again; whether
        # to take it back is the next choice.
        options["scoop_water"] = text(f"fill the empty bucket from the water source at {_cell(facts.get('water_source_in_reach'))}.")
    options.update(water_options(facts, text))
    food_item, food = meal_item(facts), facts.get("food")
    if isinstance(food_item, str) and food_item and isinstance(food, (int, float)) and food < 20:
        options["eat"] = text(f"eat {food_item} from the inventory.")
    # The timing is Decision's: the Body only reports an owned bed it can click
    # now under an explicit Agent rule. Head distance stays in the facts.
    options.update(end_bed_options(facts, stop=stop))
    near = hostiles(facts)
    target = _hurt_target(near, facts)
    fight = melee_target(near, facts)
    if fight is not None and isinstance(fight.get("id"), str) and fight["id"]:
        fight_words = f"{fight['name']} ({fight['dist']:.0f} blocks away{_wound_words(fight)})"
        hand = _main_hand(facts)
        weapon = fight_weapon(facts)
        if weapon and weapon != hand:
            # The Body draws it before the first swing; "with the cobblestone
            # in the main hand" was said while an iron sword was in the bag.
            held_with = f" with the {weapon} from the inventory"
        else:
            held_with = f" with the {hand} in the main hand" if hand and hand != "nothing" else " with bare hands"
        # Said in the option: with only "in melee", a zombie at one block
        # and an iron sword in hand still lost to fleeing.
        group = [mob for mob in near if mob["dist"] <= FIGHT_RADIUS and mob.get("in_sight") is not False]
        how = " striking when the blow is recharged and stepping back out of reach between blows"
        if holds_shield(facts):
            how += ", the shield in the off hand raised against arrows and a creeper's blast"
        elif can_ready_shield(facts):
            how += ", drawing a carried shield into the empty off hand"
        if fight.get("arena_wide_pursuit"):
            options["engage"] = text(f"fight back against the {fight_words} in melee{held_with}.")
        elif len(group) > 1:
            named = "; ".join(f"{mob['name']} {mob['dist']:.0f} blocks away{_wound_words(mob)}" for mob in group[:RUN_NAMES_MAX])
            options["engage"] = text(f"fight the hostile mobs at hand ({named}) in melee{held_with}, one after another,{how}.")
        else:
            options["engage"] = text(f"fight back against the {fight_words} in melee{held_with},{how}.")
        weak = fight.get("weak_part")
        if isinstance(weak, Mapping) and weak.get("part") == "head":
            # What the blow does, from the game's own rules: the Body strikes the head.
            share = weak.get("others_take")
            options["engage"] += (" The Body strikes its head: a blow on the head does full damage, on any other"
                                  f" part {'a quarter' if share == 0.25 else f'{share:g} of it'}.")
        if fight.get("crystals_heal") is True:
            options["engage"] += crystals_heal_sentence(facts)
        options["engage"] += target_trade(fight, facts, group=group[:RUN_NAMES_MAX] if len(group) > 1 else None)
        if fight.get("in_sight") is False:
            # A fact and what the call does with it: engage_entity paths to
            # the mob, through or around what stands between.
            options["engage"] += (f" The {fight['name']} is out of the Body's sight behind blocks: to reach "
                                  "it, the Body digs through them or goes around.")
        source = _hurt_source(facts)
        if source is not None and source.get("id") == fight.get("id"):
            source_sentence = _hurt_source_sentence(facts)
            if source_sentence:
                options["engage"] += " " + source_sentence
    if target is not None:
        target_words = f"{target['name']} ({target['dist']:.0f} blocks away{_wound_words(target)})"
        if isinstance(target.get("id"), str) and target["id"]:
            bows, arrows = archery(facts)
            if bows and arrows:
                bow = bows[0]
                options["ranged"] = text(f"shoot the {target_words} with the {bow} from the inventory.")
                consequence = PROJECTILE_CONSEQUENCES.get(str(target.get("type") or ""))
                if consequence:
                    options["ranged"] += " " + consequence
                record = shot_record_sentence(facts, target)
                if record:
                    options["ranged"] += " " + record
                close = strikers(near)[:RUN_NAMES_MAX]
                if close:
                    # A wither skeleton at two blocks was shot at while it hit
                    # the Body; the option said nothing of what the draw costs.
                    named = _and([f"the {mob['name']} at {_blocks(mob['dist'])} blocks" for mob in close])
                    options["ranged"] += (f" Drawing the bow takes about a second; {named} "
                                          f"{'is' if len(close) == 1 else 'are'} within striking reach of the Body.")
                options["ranged"] += f" Arrows left: {arrows}."
                if target.get("projectiles_glance") is True:
                    # The game's own rule: while it sits, arrows glance off it.
                    options["ranged"] += (f" The {target['name']} is perched: while it sits, arrows glance off it"
                                          " and do it no harm; a sword blow on it does.")
                if target.get("crystals_heal") is True:
                    options["ranged"] += crystals_heal_sentence(facts)
        dodge = arena_dodge(target, facts)
        if dodge:
            # A dodge steps on level ground only: with no such step from here
            # it is no way out, and the frame says the ground (drops_beside).
            if dodge_stands(facts) != []:
                options["move_away"] = text(f"move away from the {target_words}.")
        elif target["dist"] < FLEE_CAP or hurting_now(target, facts):
            # The run is away from every hostile seen (from_hostiles), so it is
            # said so, each one named. Named after one mob only, a creeper coming
            # in was in no option ("run from the Skeleton" while a creeper walked up
            # and blew); in replayed frames run was chosen more often with every
            # mob named.
            around = _run_mobs(near)[:RUN_NAMES_MAX]
            escape = protection_plan("move_away", {"from_hostiles": True}, facts)
            ending = escape_words(escape) if escape else RUN_ENDS
            if len(around) > 1:
                named = "; ".join(f"{mob['name']} {mob['dist']:.0f} blocks away{_wound_words(mob)}"
                                  + (", coming closer" if mob.get("approaching") is True else "")
                                  for mob in around)
                options["move_away"] = text(
                    f"run from the hostile mobs around the Body ({named}) {ending}")
            else:
                options["move_away"] = text(f"run from the {target_words} {ending}")
        walled = [mob for mob in no_way_through(facts)
                  if mob.get("id") == target.get("id") or mob in near[:RUN_NAMES_MAX]][:RUN_NAMES_MAX]
        if "move_away" in options and target.get("in_sight") is False and not any(
                mob.get("id") == target.get("id") for mob in walled):
            options["move_away"] += _blocked_sight(target, moving=True)
        if "move_away" in options and walled:
            # A creeper behind blocks with no way through was run from every
            # second and a half for a minute; each run stood still and said
            # "away" while the Agent's work waited.
            # What the exposure walk found from where each mob is now, not a wall that holds.
            named = _and([f"the {mob['name']}" for mob in walled])
            options["move_away"] += (f" The current exposure check found no route from {named} to the Body; running "
                                     f"gains nothing against {'it' if len(walled) == 1 else 'them'} while that holds.")
        if "move_away" in options and target.get("type") in FAST_CHASERS and "moves_at" not in target:
            options["move_away"] += f" A {target['name']} is faster than the Body; running does not lose it."
        if "move_away" in options:
            cell = exposure.here(facts)
            if cell is None:
                fliers = set()
            else:
                shooters = {source.id for source in cell.reaching() if source.way == "shot"}
                fliers = {mob["name"] for mob in near if mob.get("flies") is True and mob.get("id") in shooters}
            for name in sorted(fliers):
                options["move_away"] += f" A {name} can fly and shoot at the Body from a distance."
            options["move_away"] += runs_short_sentence(facts)
            # Chosen at the end of a won fight, the run left the last zombie at
            # 5 health beside the Body and took it 14 blocks off.
            left = [mob for mob in near if within_sword_reach(mob["dist"]) and mob.get("in_sight") is not False]
            if left:
                options["move_away"] += " Moving away leaves within the Body's reach: " + _and([
                    f"the {mob['name']} at {_blocks(mob['dist'])} blocks"
                    + _health_words(mob)
                    for mob in left[:RUN_NAMES_MAX]]) + "."
        # What the step can do: it walks at most DODGE_STEP_REACH cells on
        # level ground, so a shooter or the dragon is not left by it, nor by
        # two of them. Not said, the dragon's dodge was chosen again and again
        # standing still. In replayed frames
        # move_away was chosen less often with this sentence, about the same
        # with the no-safe-point words too; adding "only off the line it is on
        # now" undid it.
        reach = mob_facts.dodge_reach(target)
        if "move_away" in options and dodge and reach > 2 * DODGE_STEP_REACH:
            options["move_away"] += (
                f" It is one step of at most {DODGE_STEP_REACH} blocks on level ground; the {target['name']} "
                f"reaches {reach:.0f} blocks, so the step does not take the Body out of its reach.")
    # No "go back to the last safe place": the program judged which place was
    # safe, and the place it kept was where the dragon's breath had just
    # landed; Decision chose leaving the cloud and going back to it in turn
    # until the Body died. Removed at the
    # user's word: leaving the danger is itself the safe move.
    # The flat question joins equivalent methods and keeps distinct calls selectable.
    cost = air_cost(facts)
    if cost:
        for key in options.keys() & {"engage", "ranged", "eat", "move_away", *STEP_OPTIONS}:
            options[key] += cost
    options.update(rule_options(facts, text))
    return with_same_failure(options, facts)


def _point(value: Any) -> tuple[float, float, float] | None:
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return (float(value[0]), float(value[1]), float(value[2]))
    return None


def potential_flow_sentence(facts: Mapping[str, Any]) -> str | None:
    place = facts.get("hurting_place")
    if isinstance(place, Mapping) and place.get("imminent") is False:
        ticks = place.get("lava_flow_in_ticks")
        if _number(ticks) and ticks > 0:
            return f"If lava spreads along the open path, it could reach this cell in {ticks / 20:g} s."
    return None


def in_hurting_place(facts: Mapping[str, Any]) -> bool:
    """Present hazard or a flow one fluid update from the Body's feet or head."""
    place = facts.get("hurting_place")
    return isinstance(place, Mapping) and (place.get("inside") is True or place.get("imminent") is True)


def area_impacts(facts: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Projected area hits at the current Body position, in the client's measured flight list."""
    here = _point(facts.get("position", facts.get("pos")))
    if here is None:
        return []
    impacts = []
    for shot in facts.get("projectiles") or ():
        if not isinstance(shot, Mapping):
            continue
        impact = _point(shot.get("impact_pos"))
        radius, ticks = shot.get("area_radius"), shot.get("in_ticks")
        if (impact and _number(radius) and radius > 0 and _number(ticks) and ticks >= 0
                and math.dist(here, impact) <= radius):
            impacts.append(shot)
    return impacts


def direct_hits(facts: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The native list contains projected intersections, not every nearby projectile.
    An incomplete area prediction is never a direct hit."""
    return [shot for shot in facts.get("projectiles") or () if isinstance(shot, Mapping)
            and "impact_pos" not in shot and "area_radius" not in shot
            and _number(shot.get("in_ticks")) and shot["in_ticks"] >= 0]


def active_escape_leg(facts: Mapping[str, Any]) -> Mapping[str, Any] | None:
    route = facts.get("escape")
    leg = route.get("active_leg") if isinstance(route, Mapping) else None
    if not (facts.get("active_action_known") or facts.get("active_action_id")) and facts.get("walking_leg"):
        # ExecutionSnapshots has matched the motion sample to the current action.
        leg = facts["walking_leg"]
    elif not isinstance(leg, Mapping) or leg.get("action_id") != facts.get("active_action_id"):
        return None
    if (not isinstance(leg, Mapping) or not leg.get("action_id")
            or facts.get("stale") or facts.get("missing") or not _cell(leg.get("to"))):
        return None
    return leg


def local_steps_needed(facts: Mapping[str, Any]) -> bool:
    """An available group route does not revoke a measured local move."""
    instinct = facts.get("instinct")
    if isinstance(instinct, Mapping) and instinct.get("active"):
        return False  # the mover owns the keys and the old step is not queued
    return not (facts.get("stale") or facts.get("missing") or head_inside_block(facts)
                or facts.get("on_ground") is False) and (place_harm(facts) or active_reach(facts))


def step_options(facts: Mapping[str, Any], text: Any) -> dict[str, str]:
    """Measured footing during danger. Decision picks the direction."""
    steps = facts.get("steps")
    incoming = area_impacts(facts) or direct_hits(facts)
    if not isinstance(steps, (list, tuple)):
        return {}
    ordinary = incoming or local_steps_needed(facts)
    sight = {}
    shooters = set()
    instinct = facts.get("instinct")
    if (not facts.get("stale") and not facts.get("missing")
            and not (isinstance(instinct, Mapping) and instinct.get("active"))
            and any(isinstance(s, Mapping) and s.get("eye_at_destination") for s in steps)
            and (here := exposure.here(facts))):
        sight = {m["id"]: m.get("eye_to_body_clear") for m in hostiles(facts) if m.get("id")}
        shooters = {s.id for s in here.reaching() if s.way == "shot" and s.via == "here"}
    options: dict[str, str] = {}
    for step in steps:
        if not isinstance(step, Mapping) or step.get("direction") not in STEP_DIRECTIONS:
            continue
        cell = _cell(step.get("to"))
        if cell is None or step.get("hurts") is True or (not incoming and step.get("hurts") is not False):
            continue
        rays = step.get("eye_at_destination")
        changes = rays if isinstance(rays, Mapping) else {}
        blocked = sum(sight.get(key) is True and changes.get(key) is False for key in shooters)
        if not ordinary and not blocked:
            continue
        words = f"step {step['direction']} to {cell}"
        if blocked:
            opened = sum(sight.get(key) is False and value is True for key, value in changes.items())
            words += f"; at that cell terrain blocks {blocked} current firing line(s) and opens {opened} from present positions"
        if step.get("edge_void") is True:
            words += ", ending at an edge with nothing below it"
        elif isinstance(step.get("edge_drop"), (int, float)) and not isinstance(step.get("edge_drop"), bool):
            words += f", ending at an edge that drops {step['edge_drop']:g} blocks"
        options[f"step_{step['direction']}"] = text(words + ".")
    return options


# The Agent's standing rules (life profile ``rules``): its own "when ..., ..."
# offered beside the protective actions under neutral keys, in list order.
RULE_PREFIX = "rule_"
# A rule argument written as this string is the nearest hostile mob of the frame.
NEAREST_HOSTILE = "nearest_hostile"


# Body defaults can be offered without evidence of a threat.
BODY_DEFAULTS = frozenset({"eat", "scoop_water"})


def _end_bed_choice(choice: Any) -> bool:
    return isinstance(choice, str) and choice.startswith("use_bed_")


def _bed_cells(facts: Mapping[str, Any]) -> list[list[int]]:
    """Cells of beds the Body owns; ledger rows win over life-local fallback."""
    rows: list[Any] = []
    own = facts.get("own_beds")
    if isinstance(own, (list, tuple)):
        rows.extend(own)
    if not isinstance(own, (list, tuple)) and isinstance(facts.get("placed_beds"), (list, tuple)):
        rows.extend(facts["placed_beds"])
    cells: list[list[int]] = []
    for row in rows:
        if isinstance(row, Mapping):
            block = str(row.get("block", "")).removeprefix("minecraft:")
            pos = row.get("pos")
        else:
            block, pos = "bed", row
        if block and block != "bed" and not block.endswith("_bed"):
            continue
        cell = _cell(pos)
        if cell is not None and cell not in cells:
            cells.append(cell)
    return cells


def owned_bed_sentence(facts: Mapping[str, Any]) -> str | None:
    """The nearest bed in the ownership record and, when known, the ordinary sleep window."""
    here = _point(facts.get("position", facts.get("pos")))
    cells = _bed_cells(facts)
    if here is None or not cells:
        return None
    distance, cell = min((math.dist(here, [n + 0.5 for n in cell]), cell) for cell in cells)
    window = sleep_window(facts)
    clock = ''
    if window['sleeping']:
        clock = ' The Body is already sleeping.'
    elif window['dimension'] == 'overworld' and window['ticks_to_sleep'] is not None:
        if window['open']:
            clock = ' The sleep window is open.'
        elif window['ticks_to_sleep']:
            clock = ' ' + sleep_clock_sentence(window['ticks_to_sleep'])
        else:
            clock = ' The game still reports daylight.'
    return f"Your nearest recorded bed is {distance:.1f} blocks away at {cell}.{clock}"


def dragon_bed_distances(facts: Mapping[str, Any]) -> list[tuple[list[int], float]]:
    """Observed distances from the visible dragon head to each owned bed."""
    dragon = next((mob for mob in hostiles(facts) if _point(mob.get("head_pos")) is not None), None)
    if dragon is None:
        return []
    head = _point(dragon["head_pos"])
    assert head is not None
    return [(cell, math.dist(head, [cell[0] + 0.5, cell[1] + 0.5, cell[2] + 0.5]))
            for cell in _bed_cells(facts)]


def dragon_bed_sentence(facts: Mapping[str, Any]) -> str | None:
    distances = dragon_bed_distances(facts)
    if not distances:
        return None
    return " ".join(f"The dragon's head is {distance:.1f} blocks from the bed at {cell}."
                    for cell, distance in distances)


def bed_explodes(facts: Mapping[str, Any]) -> bool | None:
    dimension = str(facts.get("dimension") or "").removeprefix("minecraft:")
    return dimension in ("the_end", "the_nether") if dimension in ("the_end", "the_nether", "overworld") else None


def end_bed_options(facts: Mapping[str, Any], *, stop: str = "") -> dict[str, str]:
    """Offer sleep only when possible. Setting spawn has its own explicit go_to_bed intent."""
    window = sleep_window(facts)
    if window["dimension"] == "overworld" and (not window["open"] or window["sleeping"]):
        return {}
    if not any(rule.get("offer") == "use_owned_bed" and (
            not rule.get("where") or guards.verdict(rule["where"], facts) == guards.HOLDS)
            for rule in own_rules(facts)):
        return {}
    here = _point(facts.get("position", facts.get("pos")))
    if here is None:
        return {}
    prefix = f"{stop} and " if stop else ""
    options: dict[str, str] = {}
    for cell in _bed_cells(facts):
        centre = [cell[0] + 0.5, cell[1] + 0.5, cell[2] + 0.5]
        if math.dist(here, centre) > 4.5:
            continue
        key = "use_bed_" + "_".join(str(value) for value in cell)
        options[key] = f"{prefix}{'use' if prefix else 'Use'} the bed at {cell} now."
    return options


def shield_now(facts: Mapping[str, Any]) -> bool:
    """Evidence of an attack now, as distinct from reach during a cooldown."""
    eating = facts.get("eat_remaining_ticks")
    # A bite that can finish before the shield must start does not compete
    # with that block. A standard shield takes five ticks to become effective.
    delay = facts.get("shield_raise_ticks")
    window = eating + (delay if _number(delay) else 5) if _number(eating) and eating > 0 else None
    return (any(window is None or shot["in_ticks"] <= window for shot in direct_hits(facts)) or any(
        contact_now(facts, mob) or (mob.get("charging_shot") and mob.get("eye_to_body_clear") is not False
                                    and mob.get("facing_body") is not False)
        for mob in hostiles(facts)))


def defensive_options(facts: Mapping[str, Any]) -> dict[str, str]:
    if facts.get("missing") or facts.get("stale") or not (direct_hits(facts) or active_reach(facts)):
        return {}
    options = {}
    if (holds_shield(facts) or can_ready_shield(facts)) and not shielding_blow(facts):
        options["shield"] = ("Block for up to 5 s, turning toward incoming hits. Forgo attacks and route movement. "
                             "Blast damage and knockback remain possible.")
    return options


def cell_action(choice: Any) -> bool:
    """A step, pour or bed use has a cell, with no need for a new mob target."""
    return choice in STEP_OPTIONS or choice in ("shield", "put_out_fire", "step_into_water", "cushion_fall", "swim_up", "dig_to_air", "go_ashore") or _end_bed_choice(choice)


def cushion_words(facts: Mapping[str, Any]) -> str | None:
    if cushion_fall_offered(facts):
        fall = facts["fall"]
        what = str(fall["lands_on"]).replace("_", " ")
        return (
            f"pour the water bucket just before landing, to land in water: fallen {float(fall.get('fallen') or 0):g} blocks "
            f"so far, the fall ends on {what} {float(fall['ground_below']):g} blocks further down; landing in water takes no health.")
    return None


def cell_options(facts: Mapping[str, Any], state: dict[str, Any]) -> dict[str, str]:
    """The same measured cells on the action and encounter panels. Predictions belong in state."""
    beds = end_bed_options(facts)
    if beds:
        state["bed_use"] = {"dimension": facts.get("dimension"), "explodes": bed_explodes(facts)}
        if sleep_window(facts)["dimension"] == "overworld":
            state["bed_use"]["sleep_window"] = "open"
        if distances := dragon_bed_distances(facts):
            state["bed_use"]["head_distance"] = [
                {"cell": cell, "blocks": round(distance, 2)} for cell, distance in distances]
        if words := agent_rules_sentence(facts):
            state["bed_use"]["rules"] = words
    steps = step_options(facts, lambda words: words.capitalize())
    if steps and (direct_hits(facts) or local_steps_needed(facts)):
        if here := _point(facts.get("position", facts.get("pos"))):
            state["body_position"] = [round(value, 2) for value in here]
    if steps and (impacts := area_impacts(facts)):
        here = _point(facts.get("position", facts.get("pos")))
        landings = {step["direction"]: (cell[0] + 0.5, cell[1], cell[2] + 0.5)
                    for step in facts["steps"] if isinstance(step, Mapping)
                    and f"step_{step.get('direction')}" in steps and not step.get("hurts")
                    and (cell := _cell(step.get("to")))}
        state["area_impacts"] = [
            {"impact_pos": shot["impact_pos"], "area_radius": shot["area_radius"], "in_ticks": shot["in_ticks"],
             "distance_now": round(math.dist(here, shot["impact_pos"]), 2),
             "distance_at_landing": {key: round(math.dist(end, shot["impact_pos"]), 2)
                                     for key, end in landings.items()}}
            for shot in impacts]
    pour = cushion_words(facts)
    def sentence(words: str) -> str:
        return words[0].upper() + words[1:]
    return {**defensive_options(facts), **fire_options(facts, sentence), **water_options(facts, sentence), **steps, **beds,
            **({"cushion_fall": pour.capitalize()} if pour else {})}


def plan_part(number: int, item: Mapping[str, Any], found: str | None) -> str:
    """One item of the Agent's plan as the plan sentences say it: with its
    condition in the Agent's words, or, when its where was checked, with what
    the check found."""
    intent = str(item.get("intent") or "").strip().rstrip(".")
    when = str(item.get("when") or "").strip().rstrip(".")
    if found in (guards.HOLDS, guards.DOES_NOT_HOLD):
        checked = "holds now" if found == guards.HOLDS else "does not hold now"
        tail = f" (its condition was checked and {checked}" + (f": {when})" if when else ")")
    else:
        tail = f" (it fits when {when})" if when else ""
    return f"{number}) “{item['id']}”: {intent}{tail}"


def is_protective(choice: Any, facts: Mapping[str, Any] | None = None) -> bool:
    """A protective action; one of the Agent's rules only on facts that show objective danger (endangered).
    The right to protect comes from the facts, never from an act's name nor from Decision's danger answer:
    a standing rule offered as protection on calm facts took the Body from the Agent's program as protection."""
    if choice in PROTECTIVE:
        return True
    if isinstance(choice, str) and choice.startswith(PROJECT_CALL):
        return False
    return (isinstance(choice, str) and (choice.startswith(RULE_PREFIX) or _end_bed_choice(choice)) and facts is not None
            and endangered(facts))


def endangered(facts: Mapping[str, Any]) -> bool:
    """Objective danger evidence on these facts: the Body is harmed now (harm_now), a creature can reach it
    (reaching_creatures: exposure, or the blow's reach of a sampled hostile while exposure is unknown), or it
    falls onto a landing that takes health (fall_harm)."""
    fall = facts.get("fall")
    return (harm_now(facts) or bool(reaching_creatures(facts)) or bool(area_impacts(facts) or direct_hits(facts))
            or (isinstance(fall, Mapping) and bool(fall_harm(fall))))


def own_rules(facts: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The Agent's own rules in force: the running item's when it has them (held with their item after a
    death, body_loop._add_item_rules), else the profile's."""
    # The runtime book removes expired session/encounter orders before a
    # frame is compiled.  Tests and replay frames without it retain the
    # profile's historical behavior.
    runtime_rules = facts.get("standing_order_rules")
    if isinstance(runtime_rules, list):
        ordinary = facts.get("item_rules")
        if not isinstance(ordinary, list):
            profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
            ordinary = profile.get("rules")
        return ([rule for rule in (ordinary if isinstance(ordinary, list) else [])
                 if isinstance(rule, Mapping)
                 and not any(key in rule for key in ("valid_for", "for_s", "until"))]
                + [rule for rule in runtime_rules if isinstance(rule, Mapping)])
    rules = facts.get("item_rules")
    if not isinstance(rules, list):
        profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
        rules = profile.get("rules")
    return [rule for rule in rules or [] if isinstance(rule, Mapping)]


def agent_rules(facts: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The running ladder item's own rules when it has them ([] for none),
    else the profile's; then
    the standing rules of the Skills the Agent has loaded, which hold either way."""
    own = own_rules(facts)
    said = {(str(rule.get("when")), str(rule.get("then"))) for rule in own}
    skill = [rule for rule in facts.get("skill_rules") or [] if isinstance(rule, Mapping)
             and (str(rule.get("when")), str(rule.get("then"))) not in said]
    return own + skill


def bind_rule_arguments(arguments: Mapping[str, Any], facts: Mapping[str, Any], *, tool: str | None = None) -> dict[str, Any] | None:
    """Bind a target and check carried inputs for ordinary and standing calls alike."""
    from minebot.app.body_capability_tools import CARRIED_ITEM_TOOLS

    if (tool in CARRIED_ITEM_TOOLS and isinstance(arguments.get("item"), str)
            and guards.verdict({"item": arguments["item"]}, facts) == guards.DOES_NOT_HOLD):
        return None
    near = hostiles(facts)
    bound: dict[str, Any] = {}
    for key, value in arguments.items():
        if value == NEAREST_HOSTILE:
            if not near:
                return None
            if key == "pos" or key.endswith("_pos"):
                if not (isinstance(near[0].get("pos"), (list, tuple)) and len(near[0]["pos"]) == 3):
                    return None
                value = [float(part) for part in near[0]["pos"]]
        bound[key] = value
    return bound


def _offered_rule(choice: str, rules: list[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """Resolve only the exact option keys emitted by rule_options."""
    return next((row for i, row in enumerate(rules, 1) if choice == f"{RULE_PREFIX}{i}"), None)


def rule_action(choice: str, facts: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The call a chosen rule runs, bound to the frame it was offered in."""
    if choice.startswith(PROJECT_CALL):
        rule = ordinary_rule(choice, facts)
    else:
        rule = _offered_rule(choice, agent_rules(facts))
    return _bind_rule(rule, facts)


def _bind_rule(rule: Mapping[str, Any] | None, facts: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    if rule is None or facts.get("stale") or facts.get("missing") or not rule_open(rule, facts):
        return None
    call = rule.get("call") if isinstance(rule.get("call"), Mapping) else {}
    arguments = call.get("arguments") if isinstance(call.get("arguments"), Mapping) else {}
    tool = call.get("tool")
    bound = bind_rule_arguments(arguments, facts, tool=tool)
    if bound is not None and tool and cannot_carry_out((str(tool), bound), facts):
        return None
    if (bound is not None and call.get("tool") in {"engage_entity", "ranged_attack"}
            and ("within" in bound or "near" in bound)
            and engaged_mob(("engage_entity", bound), facts) is None):
        return None
    return None if bound is None or not call.get("tool") else (str(call["tool"]), bound)


PROJECT_CALL = "rule_job_"


def call_project(choice: str) -> str | None:
    return choice.removeprefix(PROJECT_CALL).rsplit("_", 1)[0] if choice.startswith(PROJECT_CALL) else None


def successor_method(choice: str, facts: Mapping[str, Any], project: Mapping[str, Any] | None,
                     revision: int | None) -> dict[str, Any] | None:
    """A preview needs the same authorization, possible calls and measured gap at handoff."""
    from minebot.app import ledger

    if (revision is None or not project or not project.get("decision_calls") or project.get("status") != "active"
            or facts.get("missing") or facts.get("stale") or not ladder_can_start(project, facts)
            or not fits_phase(project, facts) or ledger.goal_reading(project, facts) != guards.DOES_NOT_HOLD):
        return None
    offered = authorized_calls(project, facts)
    if choice not in offered:
        return None
    return {"revision": revision, "rule": offered[choice], "available": list(offered),
            "progress": ledger.measure_reading(project["measure"], facts, facts.get("remembered") or ())}


def authorized_calls(project: Mapping[str, Any], facts: Mapping[str, Any]) -> dict[str, dict]:
    """Project-local choices share ordinary call binding. Only an explicit where requires proof."""
    methods = {}
    for index, rule in enumerate(project.get("rules") or (), 1):
        if (not rule.get("call") or any(k in rule for k in ("valid_for", "for_s", "until"))
                or guards.verdict(rule.get("where"), facts) not in (None, guards.HOLDS)):
            continue
        action = planned_action(_bind_rule(rule, facts), facts)
        if not action or cannot_carry_out(action, facts) or material_shortage(action, facts):
            continue
        key = f"{PROJECT_CALL}{project['id']}_{index}"
        methods[key] = dict(rule, project=project["id"], purpose=project["intent"],
                            measure=project["measure"], method=call_text(*action))
    return methods


def project_calls(facts: Mapping[str, Any]) -> dict[str, dict]:
    """An idle method never becomes a permanent profile rule or a protective takeover."""
    from minebot.app import ledger

    projects = [p for p in (facts.get("life_profile") or {}).get("projects") or () if p.get("decision_calls")]
    if not projects or facts.get("stale") or facts.get("missing"):
        return {}
    eligible = {n["id"] for n in ledger.needs_view(facts, {"projects": projects}) if ledger.workable(n)}
    blocked = facts.get("scope_blocked") or {}
    return {key: rule for p in projects if p["id"] in eligible and p["id"] not in blocked
            for key, rule in authorized_calls(p, facts).items()}


def ordinary_rule(choice: str, facts: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """An Agent-authored call Decision can choose now. Timed orders have their own lifecycle."""
    if not choice.startswith(RULE_PREFIX) or facts.get("missing") or facts.get("stale"):
        return None
    if choice.startswith(PROJECT_CALL):
        return project_calls(facts).get(choice)
    rule = _offered_rule(choice, own_rules(facts))
    if not rule or not rule.get("call") or any(key in rule for key in ("valid_for", "for_s", "until")):
        return None
    return rule if guards.verdict(rule.get("where"), facts) in (None, guards.HOLDS) else None


def rule_open(rule: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    """A rule may start unless its where, checked on the frame's facts, does not hold."""
    return guards.verdict(rule.get("where"), facts) != guards.DOES_NOT_HOLD


def agent_rules_sentence(facts: Mapping[str, Any]) -> str | None:
    """Rules without calls are standing instructions, in the Agent's words."""
    words = []
    for rule in agent_rules(facts):
        if rule.get("call") is None and rule_open(rule, facts):
            when = str(rule.get("when") or "").strip().removeprefix("when ").removeprefix("When ")
            then = str(rule.get("then") or "").strip().rstrip(".")
            words.append(f"when {when}, {then}")
    return "The Agent's standing rules, in its words: " + "; ".join(words) + "." if words else None


def material_shortage(action: tuple[str, Mapping[str, Any]], facts: Mapping[str, Any]) -> dict[str, int] | None:
    tool, params = action
    if tool == "pillar_up":
        return pillar_shortage(_inventory(facts), params.get("blocks", PILLAR_HEIGHT),
                               params.get("scaffold_blocks", PILLAR_BLOCKS))
    return None


def escape_words(escape: Mapping[str, Any]) -> str:
    if escape.get("reason") == "no_escape":
        budget = escape.get("budget_ticks")
        within = f" within the {budget / 20:g} s search budget" if _number(budget) else ""
        return f"no group retreat found that reduces exposure or gains distance{within}."
    if escape.get('reason') or not escape.get('to') or not _number(escape.get('ticks')):
        return str(escape.get('reason') or 'unknown')
    return f"toward {escape['to']} (about {escape['ticks'] / 20:g} s), then check distance again."


def protection_plan(tool: str, params: Mapping[str, Any], facts: Mapping[str, Any]) -> Mapping[str, Any]:
    plan = None
    if tool == "shelter_in_place" and params.get("action", "seal") == "seal":
        plan = facts.get("shelter")
    elif tool == "move_away" and params.get("from_hostiles") and not params.get("threat_kind"):
        plan = facts.get("escape")
    return plan if isinstance(plan, Mapping) else {}


def planned_action(action: tuple[str, dict[str, Any]] | None, facts: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    if action is None:
        return None
    tool, params = action
    plan = protection_plan(tool, params, facts)
    if plan.get("reason") or premise_gone(premise_of(tool), params, facts):
        return None
    if tool == "move_away" and (to := _cell(plan.get("to"))):
        # The cell the plan was made from and the ticks it priced the walk at: the walk takes the planned cell only
        # from where it was planned, gives up on it within twice its price, and goes on to the stands of now.
        step = plan.get("first_step") if isinstance(plan.get("first_step"), Mapping) else {}
        # One planned cell is not a retreat.  Keep fresh exposure checks after
        # reaching it so a group cannot close the distance during the handoff.
        return tool, {**params, "escape_target": to, "escape_budget_ticks": plan["budget_ticks"], "maintenance_checks": 3,
                      **({"escape_from": start} if (start := _cell(step.get("from"))) else {}),
                      **({"escape_ticks": plan["ticks"]} if _number(plan.get("ticks")) else {})}
    return action


def calm_known(facts: Mapping[str, Any]) -> bool:
    """No objective danger (endangered) on a sample of now (no older than exposure counts its own readings fresh:
    STALE_TICKS game ticks of 50 ms) with an exposure reading; False when either is unknown or the sample stale."""
    age = sample_age_s(facts.get("sampled_at_ms"))
    return (age is not None and age * 20 <= exposure.STALE_TICKS and exposure.here(facts) is not None
            and calm(facts) and not endangered(facts))


# Whether a Body step has anything left to do physically, read on the facts of now where it is offered and again as
# it goes out (premise_gone). A plan picks its steps on older facts: an Agent program is written from a frame seconds
# old, a standing rule is offered on the frame of its opportunity. A step whose declared goal (registry.Premise) is
# already so is not offered nor sent; the plan gets that fact instead. Why the step is wanted is the caller's: the
# tool never guesses a motive. Each reading says in words what is already so, or None when there is something left
# to do or it cannot be told.
def _cell_closed(_params: Mapping[str, Any], facts: Mapping[str, Any]) -> str | None:
    """The Body's shelter fact says its cell needs no block where it stands: nothing is left to close."""
    plan = facts.get("shelter")
    if (isinstance(plan, Mapping) and plan.get("blocks_needed") == 0 and not plan.get("depth")
            and not plan.get("reason") and not plan.get("dry_cell")):
        return "the walls and roof around the Body are already closed"
    return None


def _no_hostile_near(params: Mapping[str, Any], facts: Mapping[str, Any]) -> str | None:
    """No hostile mob is seen within the call's own within (anywhere seen, without one); None without an entity read."""
    if not any(isinstance(facts.get(key), (Mapping, list, tuple)) for key in HOSTILE_KEYS):
        return None
    within = params.get("within")
    if not isinstance(within, (int, float)) or isinstance(within, bool):
        return None if hostiles(facts) else "no hostile mob is seen"
    return None if any(mob["dist"] <= within for mob in hostiles(facts)) else f"no hostile mob is within {within:g} blocks"


PREMISE_READINGS: dict[str, Callable[[Mapping[str, Any], Mapping[str, Any]], str | None]] = {
    "open_cell": _cell_closed,
    "hostile_near": _no_hostile_near,
}


def premise_gone(premise: Any, params: Mapping[str, Any] | None, facts: Mapping[str, Any]) -> str | None:
    """What of a step's declared goal (registry.Premise) is already so on these facts, in words; None when there is
    something left to do, the declaration does not apply to these arguments, or a reading cannot tell."""
    params = params or {}
    if premise is None or not premise.applies(params):
        return None
    return next((gone for name in premise.goal if (gone := PREMISE_READINGS[name](params, facts)) is not None), None)


def shelter_words(plan: Mapping[str, Any]) -> str:
    words = ""
    if plan.get("dry_cell"):
        words += f" First walk to dry ground at {plan['dry_cell']}."
    if plan.get("blocks_needed") is not None:
        words += f" The inventory holds {plan.get('blocks_held', '?')} of {plan['blocks_needed']} blocks needed at that level."
    if reason := plan.get("reason"):
        words += f" The Body cannot seal here: {reason.replace('_', ' ')}."
    elif plan.get("depth"):
        words += f" Sealing requires digging down {plan['depth']} blocks."
    return words


def rule_options(facts: Mapping[str, Any], text: Any = None) -> dict[str, str]:
    """Each call-rule the Body can carry out now, in the Agent's words."""
    write = text or (lambda action: action[0].upper() + action[1:])
    options: dict[str, str] = {}
    for index, rule in enumerate(agent_rules(facts), start=1):
        key = f"{RULE_PREFIX}{index}"
        action = rule_action(key, facts)
        # A rule whose call has nothing left to do or no reason now is not offered (premise_gone): offered anyway, a
        # seal of a closed cell and a fight with no hostile near were chosen in turn, each ending at once.
        if action is not None and premise_gone(premise_of(action[0]), action[1], facts) is None:
            when = str(rule.get("when") or "").strip().removeprefix("when ").removeprefix("When ")
            then = str(rule.get("then") or "").strip().rstrip(".")
            words = f"the Agent said: “when {when}, {then}”."
            plan = protection_plan(*action, facts)
            if plan and action[0] == "shelter_in_place":
                words += shelter_words(plan)
            elif plan and action[0] == "move_away":
                words += (" " if plan.get("reason") else " Run ") + escape_words(plan)
            elif shortage := material_shortage(action, facts):
                words += (f" The Body cannot pillar up: the inventory holds {shortage['blocks_held']} of "
                          f"{shortage['blocks_needed']} required scaffold blocks.")
            else:
                words += " Do that now."
            options[key] = write(words)
            # The rule said with what it does to health now: "stand and shoot"
            # was chosen again and again while the dragon's breath took most of
            # the Body's health.
            if hurt_here(facts) is not None and action[0] in STAND_STILL_TOOLS:
                options[key] += " Doing it, the Body stays where it is losing health."
            if action[0] in STAND_STILL_TOOLS or action[0] in {"engage_entity", "move_away", "raise_shield"}:
                options[key] += air_cost(facts)
            if action[0] == 'engage_entity':
                options[key] += target_trade(engaged_mob(action, facts), facts)
    return options


def engaged_mob(action: tuple[str, Mapping[str, Any]], facts: Mapping[str, Any], *,
                continue_melee: bool = False) -> dict[str, Any] | None:
    """The creature a melee call fights: the nearest hostile, or the one its target names by id or kind."""
    if action[0] != "engage_entity":
        return None
    target = str(action[1].get("target") or action[1].get("target_spec") or "").removeprefix("minecraft:")
    near = hostiles(facts)
    params = action[1]
    if "within" in params:
        # Older entity samples report centre distance as dist. A nearest-part
        # measurement alone cannot authorize a centre-bounded selector.
        for mob in near:
            if "dist2" not in mob and "nearest_dist" not in mob:
                mob["dist2"] = mob["dist"] ** 2
    if target == NEAREST_HOSTILE:
        if "within" not in params and "near" not in params:
            return melee_target(near, facts, selector=params)
        matches = melee_candidates([m for m in near if m["dist"] <= MELEE_OFFER],
                                   params.get("melee_order") or melee_order(facts))
    else:
        matches = [m for m in near if target and target in (str(m.get("id")), m.get("type"), m.get("name"))]
        # A proposal to keep fighting a kind of mob need not pick another
        # individual whenever the last hit knocks the current victim back.
        # Keep explicit selectors and the independent target choice intact.
        live = facts.get("melee_target_id") if continue_melee else None
        if live and not (params.get("near") or params.get("melee_order")):
            current = next((m for m in matches if m.get("id") == live and m.get("in_sight") is True), None)
            if current and ("within" not in params or isinstance(select_entity_match(
                    [current], target, scope="frame", radius=64, within=params["within"]), dict)):
                return current
    if not matches:
        return None
    if "within" not in params and "near" not in params:
        return matches[0]
    selected = select_entity_match(matches, target, scope="frame", radius=64, near=params.get("near"),
                                   within=params.get("within"))
    return selected if isinstance(selected, dict) else None


# Calls a rule may name that leave the Body where it stands.
STAND_STILL_TOOLS = frozenset({"ranged_attack", "consume_item", "use_item", "equip_item", "use_on_entity", "use_on_block"})


# What a running protective action is judged on.
PROTECTION_FACTS = ("body", "threats", "exchange", "switch_cost", "inventory", "main_hand", "position")


def protection_state(state: Mapping[str, Any], facts: Mapping[str, Any], lead: tuple[str, ...]) -> dict[str, Any]:
    """The facts protection is judged on, with the time of day after the body line.

    The Agent's rules say "when it is dusk or night"; these frames never said
    which, and with zombies near at night the seal rule was not chosen.
    """
    out: dict[str, Any] = {}
    for key in tuple(lead) + PROTECTION_FACTS:
        if state.get(key):
            out[key] = state[key]
        if key == "body":
            daylight = daylight_sentence(facts.get("time"), facts.get("dimension"))
            if daylight:
                out["daylight"] = daylight
    return out


def running_seal(tool: str, params: Mapping[str, Any] | None, choice: str) -> str | None:
    """What a running protective seal is doing, said as a fact.

    Without it the frame showed only the threats, and the Agent's rule "keep
    sealing while no mob is in the cell" had nothing to apply to: Decision left
    the half-built walls to fight. In a replay of that frame the seal rule was
    chosen every time with this sentence and the daylight line, and never
    without. Flights stay unsaid.
    """
    if tool != "shelter_in_place" or str((params or {}).get("action") or "seal") != "seal":
        return None
    rule = f", as the Agent's rule {choice[len(RULE_PREFIX):]} said" if choice.startswith(RULE_PREFIX) else ""
    return f"The Body is sealing itself in where it stands{rule}; the walls are not finished yet."


def running_fight(facts: Mapping[str, Any], current: str, target_id: Any) -> tuple[str, str] | None:
    """The fight a running protective action is in, bound to its own target:
    the sentence for the frame and the option that carries it on.

    The options name the nearest hostile; a Body fighting the perched dragon
    with an enderman nearer had no way to go on fighting the dragon: sword
    attacks on the perched dragon were each replaced within seconds, none
    swung. In replayed perched-dragon frames fighting went on far more often
    and fleeing nearly stopped with this sentence and option.
    Fights only: a flight said as running
    kept fleeing while health fell.
    """
    if current not in {"engage", "ranged"} or not target_id:
        return None
    target = (engaged_mob(('engage_entity', {'target': target_id}), facts) if current == 'engage'
              else next((item for item in hostiles(facts) if str(item.get('id')) == str(target_id)), None))
    if target is None:
        return None
    words = f"{target['name']} ({target['dist']:.0f} blocks away{_wound_words(target)})"
    if current == "engage":
        # The hand may hold a building block during pursuit. Only the
        # observed distance to the nearest part establishes this gap.
        if within_sword_reach(target.get("nearest_dist")) is False:
            closest = f"{target['name']} ({target['nearest_dist']:g} blocks to the nearest part{_wound_words(target)})"
            return (f"The Body is pursuing the {closest}, currently out of melee reach ({BODY_REACH:g} blocks).",
                    f"Keep fighting the {closest} by closing to melee range." + target_trade(target, facts))
        if target.get("in_sight") is False:
            return (f"The Body is pursuing the {words}, currently out of sight.",
                    f"Keep pursuing the {words}." + target_trade(target, facts))
        if (weapon := fight_weapon(facts)) and weapon != _main_hand(facts):
            return (f"The Body is engaging the {words}, the melee weapon is not in hand.",
                    f"Keep engaging the {words}." + target_trade(target, facts))
        hand = _main_hand(facts)
        held = f" with the {hand}" if hand and hand != "nothing" else ""
        return (f"The Body is fighting the {words} in melee{held}.",
                f"Keep fighting the {words} in melee{held}, as the Body is doing now."
                + target_trade(target, facts))
    return (f"The Body is shooting at the {words}.", f"Keep shooting at the {words}, as the Body is doing now.")


def switch_cost_words(facts: Mapping[str, Any]) -> str:
    """What replacing the running action by another costs while a hostile creature is in view: from the stop until
    the next action's first native step the Body does nothing (fact switch_gap_s, the running median of this run's
    switches; unsaid until one is measured). Said once in the frame's state, not on each option that replaces the
    running action."""
    gap = facts.get("switch_gap_s")
    if not isinstance(gap, (int, float)) or isinstance(gap, bool) or not hostiles(facts):
        return ""
    return f"Changing the running action for another leaves the Body without an action for about {gap:.1f} s."


def _health_words(mob: Mapping[str, Any]) -> str:
    """The mob's health as far as its facts carry it."""
    if "health" not in mob:
        return ""
    if "max_health" not in mob:
        return f" with {mob['health']:.0f} health"
    return f" with {mob['health']:.0f} of {mob['max_health']:.0f} health"


# Creatures calm until provoked (a look at an enderman's eyes, a hit, a
# spider in daylight, a piglin beside gold): they walk up or shoot only once
# angered, which the Body sees as the creature's aggressive fact. Every other
# hostile creature attacks a player on sight.
CALM_UNTIL_PROVOKED = frozenset({"enderman", "zombified_piglin", "piglin", "spider", "cave_spider", "wolf", "bee",
                                 "polar_bear", "llama", "trader_llama", "iron_golem", "panda", "goat", "dolphin"})


def running_default(facts: Mapping[str, Any], current: str,
                    offered: Mapping[str, str] | None = None) -> tuple[str, str] | None:
    """A running Body default (one that protects nothing: BODY_DEFAULTS) said
    as what the Body is doing now: the sentence for the frame and the option
    that carries it on.

    Offered only as a step to take ("Mine the exposed ore block nearby."), the
    mining under way read as a new step in a frame that asks how the Body
    protects itself: Decision stopped it for a seal, a stay or the Agent with
    no creature able to reach the Body through the rock. With the work said as
    running, replayed frames of the kind went on mining."""
    if current not in BODY_DEFAULTS:
        return None
    text = str((protective_options(facts) if offered is None else offered).get(current)
               or DEFAULT_ACTION_INTENTS.get(current) or "").rstrip(".")
    if not text:
        return None
    return f"The Body is doing this now: {text[:1].lower()}{text[1:]}.", f"{text}, as the Body is doing now."


def protecting_options(facts: Mapping[str, Any], current: str, target_id: Any = None, *, tool: str = '') -> dict[str, str]:
    """While a protective action runs, every frame asks the protective choice
    again; the running action is one of the options, not a "keep going".
    Offered "keep going", Decision kept fleeing at one block while most of
    the health went. A fight is carried on under its
    own target (running_fight); a running Body default is said as running
    (running_default)."""
    options = protective_options(facts)
    carried = running_default(facts, current, options)
    if carried is not None:
        options = {current: carried[1], **{key: text for key, text in options.items() if key != current}}
    elif current.startswith(RULE_PREFIX) and current not in options:
        # An unbound rule is not a new call. Only the already running action can continue.
        if tool and tool != 'engage_entity':
            options[current] = f"Continue the running {tool}; the rule cannot start anew here."
    elif current not in options and current not in {"step_into_water", "swim_up", "dig_to_air", "go_ashore"}:
        options = {current: DEFAULT_ACTION_INTENTS.get(current, current), **options}
    fight = running_fight(facts, 'engage' if tool == 'engage_entity' else current, target_id)
    if fight is not None:
        options = {"keep_fighting": fight[1] + air_cost(facts), **options}
    # Under a stance staying is one of the protective choices here too: a
    # flight under a stance that still held went on and on, the Body stepping
    # back and forth a few blocks with the mobs far away.
    hold = hold_option(facts)
    if hold:
        options["stay_put"] = hold
    options["call_agent"] = "Hand control back to the Agent for a new plan." + handback_words(facts, current)
    return options


# The Agent's next call comes about this many seconds after control is handed
# back: the median over the hand-backs of from-zero runs, most of them 5 to 15.
AGENT_NEXT_CALL_S = 10


def handback_words(facts: Mapping[str, Any], running: str = "") -> str:
    """What handing control back does to the Body while a hostile mob is in
    the frame: a running protective action stops and the Body stands with the
    mobs until its next choice, and the Agent's next call comes only after
    its turn. Said only as "a new plan", it was chosen in the middle of a
    fight with two mobs at hand; the fight stopped, and the Body was down to
    one health before the Agent's call came. Nothing is said when no hostile
    mob is in view."""
    if not hostiles(facts):
        return ""
    later = f"the Agent's next call comes about {AGENT_NEXT_CALL_S} seconds later"
    if running:
        return f" The Body stops and stands where it is until its next choice; {later}."
    return f" {later[0].upper()}{later[1:]}."


# After protection begun while idle, staying leaves the next step to the
# idle loop unless a program has since asked for control. Said as "wait for the next
# step", the 9B Instant Decision handed back to the Agent a third of the time
# in replay once the stale surface option was gone; said this way it nearly
# always stayed, as an earlier model did.
IDLE_AGAIN = "Go back to being idle where the Body is; the idle Body chooses its next step itself."


def idle_return(facts: Mapping[str, Any]) -> str:
    if (facts.get("program_work") or {}).get("pending_intent"):
        return "End protection so the waiting program can take control."
    return IDLE_AGAIN


def after_default_options(
    *, original_call: str, intent: str, default_call: str, result: Mapping[str, Any] | None,
    facts: Mapping[str, Any] | None = None, protective_choice: str = "",
) -> dict[str, str]:
    """What the Body may do once a protective action has ended: go back (or
    stay), any protective action the facts allow now, owned spare equipment,
    or the Agent.

    Offered as "Run the same call again", a fight refused at low health was
    repeated again and again under a skeleton's arrows; named beside the
    others, the replay chose to move away every time.  The one
    that just ended follows the same eligibility as the others: offered
    anyway, going back to the safe place where the Body already stood was
    chosen again and again in a row."""
    if dead(facts or {}):
        return {}
    result = result if isinstance(result, Mapping) else {}
    if original_call:
        options = {"resume": f"Go back to the earlier work, {original_call}" + (f", for: “{intent}”" if intent else ".")}
    else:
        options = {"stay": idle_return(facts or {}) + behind_blocks_sentence(facts or {})}
    options.update(protective_options(facts or {}))
    options.update(equipment_options(facts or {}, result, call=default_call))
    # Handing back is said with its true meaning, as in every other frame:
    # the plan itself cannot work as it is.
    options["call_agent"] = f"Do not go back and {HANDBACK_CALL}" + handback_words(facts or {})
    return options


def on_the_way_sentence(call: str, before: Any, after: Any) -> str | None:
    """What an action the Body chose on the way brought into the inventory,
    or None when either count is unknown."""
    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        return None
    try:
        gained = {str(name): int(count or 0) - int(before.get(name) or 0) for name, count in after.items()}
    except (TypeError, ValueError):
        return None
    return f"The Body's own action on the way, {call}, brought {gained_words(gained)} into the inventory."


# Distinguish a temporary obstacle from a plan that needs revising.
HANDBACK_CALL = "hand control back to the Agent because the plan itself cannot work as it is; the Agent makes a new plan."


def nearby_players(facts: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    # Native action frames and perception reads use different names for the
    # same bounded entity sample. An explicit empty sample is authoritative.
    entities = next((facts[key] for key in ("nearby_entities", "entities", "entities_near")
                     if isinstance(facts.get(key), (list, tuple))), [])
    return [item for item in entities
            if isinstance(item, Mapping)
            and str(item.get("entity_type", item.get("type", ""))).removeprefix("minecraft:") == "player"]


def player_distance(player: Mapping[str, Any], facts: Mapping[str, Any]) -> float | None:
    if (measured := entity_distance(player)) is not None:
        return measured
    here, there = facts.get("position", facts.get("pos")), player.get("pos")
    if isinstance(here, (list, tuple)) and isinstance(there, (list, tuple)) and len(here) == len(there) == 3:
        return sum((float(a) - float(b)) ** 2 for a, b in zip(here, there)) ** 0.5
    return None


def life_running_options(facts: Mapping[str, Any], running: str) -> dict[str, str]:
    """A running life action: the same idle range with the running action under
    its own name, first.  Offered only as "Keep doing the current life activity:
    __reflex_look_at(...)", it was never chosen: following a walking player
    switched between follow, approach and look every frame (offline it
    switched every time; named, it nearly always carried on)."""
    options = idle_options(facts)
    if running in options:
        return {running: options[running], **{key: text for key, text in options.items() if key != running}}
    return options


def _cell(value: Any) -> list[int] | None:
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return [math.floor(v) for v in value]
    return None


def _predicted_point(value: Any) -> str | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        parts = [float(part) for part in value]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(part) for part in parts):
        return None
    return "[" + ", ".join(f"{part:.3f}".rstrip("0").rstrip(".") for part in parts) + "]"


def home_candidates(facts: Mapping[str, Any]) -> list[list[int]]:
    """Where going home walks to: the Agent's arrival cells, else the home anchor."""
    profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
    home = profile.get("home") if isinstance(profile, Mapping) else None
    if not isinstance(home, Mapping):
        return []
    points = home.get("arrival_positions") or [home.get("pos")]
    return [cell for cell in (_cell(point) for point in points) if cell is not None]


def home_arrival(candidates: list[list[int]], cells: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Whether the Body fits in each candidate: feet and head clear, solid below.

    A cell the read did not cover, or reported UNKNOWN, leaves that candidate
    unknown; only a read that shows a block in the way says it cannot be used.
    """
    by_pos = {}
    for fact in cells or ():
        if isinstance(fact, Mapping) and all(isinstance(fact.get(axis), int) for axis in "xyz"):
            by_pos[(fact["x"], fact["y"], fact["z"])] = fact
    out = []
    for x, y, z in candidates:
        feet, head, below = (by_pos.get((x, y + dy, z)) for dy in (0, 1, -1))
        known = [fact for fact in (feet, head, below) if fact is not None and fact.get("state") != "UNKNOWN"]
        blocked = [f"{fact.get('type', '').removeprefix('minecraft:')} {name}"
                   for name, fact in (("at feet height", feet), ("at head height", head))
                   if fact is not None and fact.get("state") not in {"CLEAR", "UNKNOWN", None}]
        if below is not None and below.get("state") == "CLEAR":
            blocked.append(f"nothing solid below ({below.get('type', '').removeprefix('minecraft:')})")
        standable = False if blocked else (True if len(known) == 3 else None)
        out.append({"pos": [x, y, z], "standable": standable, **({"blocked": blocked} if blocked else {})})
    return out


def home_target(facts: Mapping[str, Any]) -> list[int] | None:
    """The first home cell not shown to be blocked; None when every one is."""
    arrival = facts.get("home_arrival")
    if isinstance(arrival, list) and arrival:
        return next((list(item["pos"]) for item in arrival
                     if isinstance(item, Mapping) and item.get("standable") is not False), None)
    candidates = home_candidates(facts)
    return candidates[0] if candidates else None


def home_here(facts: Mapping[str, Any]) -> bool:
    """The Body is in the home's dimension; a home written without one is in the overworld.

    A frame that does not say its dimension is taken as the home's.
    """
    profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
    home = profile.get("home") if isinstance(profile, Mapping) else None
    here = dimension_id(facts.get("dimension"))
    if not isinstance(home, Mapping) or here is None:
        return True
    return here == (dimension_id(home.get("dimension")) or "minecraft:overworld")


def home_portal(facts: Mapping[str, Any]) -> list[int] | None:
    """The nearest known portal on this side that the Body came through from the home's dimension, or went into."""
    profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
    home = profile.get("home") if isinstance(profile, Mapping) else None
    here, position = dimension_id(facts.get("dimension")), facts.get("position", facts.get("pos"))
    if not isinstance(home, Mapping) or here is None or _cell(position) is None:
        return None
    there = dimension_id(home.get("dimension")) or "minecraft:overworld"
    ends = [_cell(a.get("pos")) for link in facts.get("known_portals") or () if isinstance(link, Mapping)
            for a, b in portal_paths(link) if a.get("dimension") == here and b.get("dimension") == there]
    ends = [cell for cell in ends if cell is not None]
    return min(ends, key=lambda cell: math.dist(cell, [float(value) for value in position])) if ends else None


def action_intent(choice: str, facts: Mapping[str, Any]) -> str:
    """The intent a reflex action runs under; going home from another dimension walks into a portal."""
    if rule := ordinary_rule(choice, facts):
        return str(rule.get("then") or choice)
    if _end_bed_choice(choice):
        return end_bed_options(facts).get(choice, choice)
    if choice == "go_home" and not home_here(facts):
        return DEFAULT_ACTION_INTENTS["go_home_portal"]
    return DEFAULT_ACTION_INTENTS.get(choice, choice)


def at_home(facts: Mapping[str, Any]) -> bool:
    """In the home's dimension and within the at-place band of the home anchor or of any arrival cell."""
    profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
    home = profile.get("home") if isinstance(profile, Mapping) else None
    if not isinstance(home, Mapping) or _position(facts.get("position", facts.get("pos"))) is None:
        return False
    if not home_here(facts):
        return False
    places = [home.get("pos"), *(home.get("arrival_positions") or [])]
    return any(_position(place) is not None and player_distance({"pos": place}, facts) <= AT_PLACE_BLOCKS
               for place in places)


def home_blocked_sentence(arrival: list[Mapping[str, Any]]) -> str:
    """What a fully blocked home looks like, for the Agent."""
    parts = [f"{item['pos']} has {' and '.join(item.get('blocked') or ['something in the way'])}"
             for item in arrival]
    return "The Body cannot stand at any home arrival position now: " + "; ".join(parts) + "."


def stay_option(facts: Mapping[str, Any], *, say_cover: bool = True) -> str:
    """Going on as the Body is, offered as a choice: it starts nothing."""
    still = STAY_UNTIL_FORM if ladder_option_form(facts) == "until" else "Stay where the Body is and wait for the next step."
    return ("Go on as the Body is: it keeps moving (the Agent's setting); wait for the next step."
            if movement_sentence(facts) else still + (behind_blocks_sentence(facts) if say_cover else ""))


def idle_options(facts: Mapping[str, Any]) -> dict[str, str]:
    """Idle range compiled from generic player/profile facts and protection."""
    if dead(facts):
        return {}
    options: dict[str, str] = {}
    profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
    players = nearby_players(facts) if profile else []
    thinking = facts.get("agent_thinking") is True
    if players:
        player = players[0]
        name = str(player.get("name") or player.get("id") or "the nearby player")
        options["look_player"] = f"Look toward {name} at the observed position."
        distance = player_distance(player, facts)
        # This is the existing approach tool's arrival band, not a judgement
        # about when the life intention has been achieved.
        if distance is not None and distance > 2:
            options["approach_player"] = f"Walk to {name} at the observed position."
        if not thinking:
            options["follow_player"] = f"Follow {name} as a moving player."
    position = _position(facts.get("position", facts.get("pos")))
    # A home cell a block now fills is not offered: walking there failed
    # again and again once a plank sat at its head height. The cells are read every idle frame, so a cleared cell
    # or a new arrival position comes back by itself.
    if position and not at_home(facts) and not thinking:
        if home_here(facts):
            target = home_target(facts)
            if target:
                options["go_home"] = f"Walk to the home position {_position(target)}."
        else:
            # From another dimension home is reached only through a portal the Body
            # has walked through; with none known the option is not offered.
            portal = home_portal(facts)
            if portal:
                home = profile.get("home") if isinstance(profile.get("home"), Mapping) else {}
                options["go_home"] = (f"Walk into the portal at {_position(portal)}; it leads to "
                                      f"{dimension_words(home.get('dimension'))}, where home is.")
    if not thinking:
        relationships = profile.get("relationships") or []
        visible = {str(p.get("name")) for p in players}
        for relationship in relationships:
            if isinstance(relationship, Mapping) and relationship.get("player") not in visible:
                name = str(relationship.get("player") or "")
                if name:
                    options.setdefault("seek_player", f"Search nearby for {name} and walk up to them.")
    # The Agent's plan ladder, in its order, also while it thinks (decision 8).
    needs = ladder_options(facts, profile)
    options.update(needs)
    for key, method in project_calls(facts).items():
        options[key] = (f"{method['project']}: {method['then']}. When {method['when']}. "
                        f"Execute {method['method']}.")
    # While a need can be worked on the Body works on one, the Agent's order the preference: staying is offered beside no need.
    if not needs:
        options["stay"] = stay_option(facts)
    scoped_out(options, facts)
    with_same_failure(options, facts)
    options.update(protective_options(facts))
    # While the Agent is thinking it is already awake; calling it adds nothing.
    if profile and not thinking:
        options["call_agent"] = "Hand control back to the Agent for a new direction." + handback_words(facts)
    return options


# Ordinary options whose motion C cannot bind to a target it checks: following and searching.
UNBOUND_MOTION = ("follow_player", "seek_player")


def scoped_out(options: dict[str, str], facts: Mapping[str, Any]) -> None:
    """Under C, leave out the ordinary moves it does not admit: unbound motion, and a walk home whose end stands
    outside R (or any walk while C is not yet watched). Protective options are not ordinary and stay."""
    from minebot.app import body_constraints

    payload = facts.get("scope")
    if not isinstance(payload, Mapping) or not payload.get("region"):
        return
    for key in UNBOUND_MOTION:
        options.pop(key, None)
    back = facts.get("scope_return")
    if isinstance(back, Mapping):
        # The dedicated return: optional, judged by a route that must keep getting shorter.
        options["return_into"] = (f"Walk back into the scope C, {back.get('d')} blocks outside it now, by a route "
                                  "the Body checks keeps getting shorter; it may go round an obstacle, and it can fail.")
    if "go_home" in options:
        binding = body_constraints.binding_of(payload)
        target = home_target(facts) if home_here(facts) else home_portal(facts)
        cell = body_constraints.foot_cell(target)
        region = binding.region
        if binding.status != "active" or cell is None or region is None or not region.contains(cell):
            options.pop("go_home")


def resume_words(after: Mapping[str, Any]) -> str:
    from minebot.app.ledger import final_read_words, inventory_effects

    spent, gained = inventory_effects(after.get("inventory_change"))
    change = (f" Spent or lost {spent}." if spent else "") + (f" Gained {gained}." if gained else "")
    report = f" It reported “{after['report']}”." if after.get("report") else ""
    where = f" in {after['dimension']}" if after.get("dimension") else ""
    if after.get("position") is not None:
        where += f" at {after['position']}"
    origin = f" from {after['paused_at']}" if after.get("paused_at") is not None else ""
    match = (f" The intervening program already executed this same call successfully ({after['matched']})."
             if after.get("matched") else "")
    # The same evidence goes through a bounded wake message. Put the
    # observation and report before the surrounding program description.
    return (f"{final_read_words(after.get('last_read'))}"
            f"Agent's intervening program ended{where} ({after.get('outcome')}).{change}{report} "
            f"Its intent: {after['intent']}. Paused at {after['step']}{origin}.{match}")


def _review_round(account: Mapping[str, Any]) -> bool:
    return bool(account.get("same_attempt") or account.get("same_furnace_attempt")
                or account.get("outcome") in {"blocked", "failed", "ran_unproven", "not_completed"})


def work_message_question(intent: str, tool: str, arguments: Mapping[str, Any],
                          messages: tuple[str, ...]) -> dict[str, Any]:
    """Only compare the old work with the later request. No new action can be authorized here."""
    return {
        "state": {"existing_work": intent[:500], "next_step": call_text(tool, arguments)[:260],
                  "later_messages": list(messages)},
        "questions": {"q": {
            "type": "choice",
            "instructions": ("Do the later player messages change whether the existing work should go on? "
                             "Consider them in order. Only the Agent may start different work."),
            "criteria": {
                "resume": "The original work can continue as authorized, including during an unrelated or status question.",
                "hand_back": "The player ended, paused, redirected or changed the terms of this work. Return it to the Agent.",
            },
        }},
    }


def method_checks(facts: Mapping[str, Any], options: Mapping[str, str]) -> dict[str, str]:
    """Jobs that need a judgment before starting, even as the only job or on timeout.

    An empty value means a method review alone. Otherwise it names the Agent's
    condition which still needs to be judged against the current facts.
    """
    from minebot.app import ledger

    profile = facts.get("life_profile") or {}
    projects = {p["id"]: p for p in profile.get("projects") or () if isinstance(p, Mapping) and p.get("id")}
    accounts = facts.get("ladder_accounts") or {}
    checks = {}
    for key in options:
        if (item := ledger.chosen_need(key)) is None:
            continue
        project = projects.get(item, {})
        account = accounts.get(item) or {}
        if account.get("resume_after") or _review_round(account) or (body_item(project) and project.get("when")):
            checks[key] = ""
        condition = project.get("when") or project.get("where")
        if condition and not body_item(project) and ladder_verdict(project, facts) != guards.HOLDS:
            checks[key] = str(condition)
    return checks


def method_review_question(facts: Mapping[str, Any], jobs: Mapping[str, str]) -> tuple[str, dict[str, Any]] | None:
    """A job can be on offer before its time. A completed method can leave its goal open."""
    from minebot.app import ledger

    checks = method_checks(facts, jobs)
    if not checks:
        return None
    accounts = facts.get("ladder_accounts") or {}
    needs = facts.get("needs")
    if not isinstance(needs, list):
        needs = ledger.needs_view(facts)
    offered = {ledger.need_key(n["id"]): n for n in needs}
    choices, review, plan = {}, {}, []
    for key, words in jobs.items():
        item = ledger.chosen_need(key)
        account = accounts.get(item) or {}
        proposal = offered.get(key) or {}
        if proposal.get("owner") == "body" and proposal.get("when"):
            # A Body proposal still needs a tactical judgment even with one
            # candidate. Its machine-checked preconditions only say it can run.
            plan.append(f"{item} proposed by the Body: desired outcome (unverified) “{proposal['says']}”. Fits when: {proposal['when']}. "
                        f"{run_account_sentence(account) if account else ''}")
            choices[key] = f"Begin {item} if it fits the situation and the authorized work."
            review[f"review_{item}"] = f"Ask the Agent whether {item} is worthwhile or needs a different approach."
            continue
        if checks.get(key) and not proposal.get("when"):
            plan.append(f"Start condition for {item}: {checks[key]}.")
        if proposal and (after := account.get("resume_after")):
            when = f" The Agent's condition for this method: {proposal['when'].rstrip('.')}." if proposal.get("when") else ""
            plan.append(f"{item} goal: {proposal['says']}. {ledger.need_words(proposal, runs_said=True)} "
                        f"{resume_words(after)}{when}")
            step = str(after.get("step") or item)[:200]
            choices[key] = f"Resume {item} now by executing {step} from here."
            review[f"review_{item}"] = f"Keep the goal and return {step} to the Agent for revision instead of repeating it."
            continue
        if not proposal or not _review_round(account):
            plan.append(f"{item}: {words}")
            if checks.get(key):
                choices[key] = f"Begin {item} only if its start condition is satisfied here."
            else:
                choices[key] = f"Begin {item}."
            continue
        need = offered[key]
        when = f" Method fits when: {need['when']}." if need.get("when") else ""
        plan.append(f"{item} goal: {need['says']}.{when} {ledger.need_words(need, runs_said=True)} "
                    f"{run_account_sentence(account)}")
        if account.get("same_attempt") or account.get("same_furnace_attempt"):
            plan.append("No change observed since this attempt in the relevant materials or surroundings.")
        choices[key] = f"Repeat {item} from the beginning. Another round of the same method fits now."
        review[f"review_{item}"] = (f"Return {item} to the Agent for the next step. This method has "
                                    "served its purpose or needs to change. Keep the goal.")
    if any(checks.values()):
        choices["stay"] = "Wait for the start conditions to change. Keep the work available."
    instructions = "Which available next action advances the goal under the Agent's conditions given the results so far?"
    return " ".join(plan), {
        "type": "choice",
        "instructions": instructions,
        "criteria": {**choices, **review},
    }


def ladder_options(facts: Mapping[str, Any], profile: Mapping[str, Any], *, checked: bool = True) -> dict[str, str]:
    """Every workable program, in the Agent's order. Project calls appear only in idle work.
    Observed resources and failed attempts inform the choice without displacing other methods."""
    from minebot.app import ledger

    viewed = facts.get("needs") if checked and isinstance(facts.get("needs"), list) else None
    needs = viewed if viewed is not None else ledger.needs_view(facts, profile, checked=checked)
    by_id = {str(item.get("id")): item for item in profile.get("projects") or () if isinstance(item, Mapping)}
    until = ladder_option_form(facts) == "until"
    blocked = facts.get("scope_blocked") if checked and isinstance(facts.get("scope_blocked"), Mapping) else {}
    eligible = [need for need in needs if str(need.get("id")) in by_id and ledger.workable(need)
                and not by_id[str(need["id"])].get("decision_calls") and str(need["id"]) not in blocked]
    options: dict[str, str] = {}
    for need in eligible:
        project = by_id[str(need["id"])]
        key = ledger.need_key(project["id"])
        where = f" in my area “{project['area']}”" if project.get("area") else ""
        when = str(project.get("when") or "").strip().rstrip(".")
        found = ladder_verdict(project, facts) if checked else None
        if found == guards.HOLDS:
            text = checked_option(project, where, when)
        elif until:
            text = until_option(project, where, when)
        else:
            text = f"Leave what I am doing and work on my project “{project['id']}”{where}: {project.get('intent', '')}"
            if when:
                text = f"{text.rstrip()}{'' if text.rstrip().endswith(('.', '!', '?')) else '.'} It fits when {when}."
        said = ledger.need_words(need, runs_said=True)
        if said:
            text = text.rstrip()
            text = f"{text}{'' if text.endswith(('.', '!', '?')) else '.'} {said}"
        options[key] = text
    return with_last_endings(options, facts)


# The option wording an experiment may switch to (MINEBOT_LADDER_OPTION_FORM=until,
# carried in the facts as ``ladder_option_form``): the item said as work toward its
# end state, "until" it holds, without "Leave what I am doing" when nothing
# runs; staying said as doing nothing. In replays of recorded idle frames the
# recorded wording read an item's end state as a statement false now, and
# fitting items were seldom started; this wording started them far more often,
# and also more often with a threat near or with the condition not holding,
# which is why it is an experiment and off by default.
LADDER_OPTION_FORMS = ("recorded", "until")
STAY_UNTIL_FORM = "Stay where the Body is and do nothing."
_ACTION_VERBS = ("cut|cook|smoke|keep|search|build|seal|reach|prepare|remain|find|finish|mine|make|get|kill|"
                 "climb|craft|hold|dig|eat|walk|break|survive|turn|open|go|bring|collect|gather|shear|place|"
                 "put|sleep|store|light|restore|renew|smelt")
# An intent that opens with an instruction, maybe after a time or condition
# phrase ("After the iron batch, smelt ...", "At camp, cook ...", "With little
# food left, walk ..."), or that says its situation and then what to do after
# a colon, is an action: "until" would make it read as a state.
_ACTION_START = re.compile(
    r"^(?:after [^,]*, |at [^,:]*[,:] ?|if [^,]*, |from [^,]*, |in the overworld, |by daylight, "
    r"|with [^:]*?, |with [^:]*: )?(?:" + _ACTION_VERBS + r")\b", re.I)


def ladder_option_form(facts: Mapping[str, Any]) -> str:
    form = facts.get("ladder_option_form")
    return form if form in LADDER_OPTION_FORMS else "recorded"


def intent_is_action(intent: str) -> bool:
    """Whether an item's intent is written as something to do rather than the state it ends in."""
    text = intent.strip()
    return bool(_ACTION_START.match(text)) or ": " in text


def until_option(project: Mapping[str, Any], where: str, when: str) -> str:
    """A ladder item in the "until" form: work on it until its intent holds,
    or, for an intent written as an action, the action after a colon."""
    intent = str(project.get("intent", "")).strip().rstrip(".").rstrip()
    fits = f" It fits when {when}." if when else ""
    head = f"Work on my project “{project['id']}”{where}"
    if not intent:
        return f"{head}.{fits}"
    if intent_is_action(intent):
        return f"{head}: {intent}.{fits}"
    lowered = intent[0].lower() + intent[1:] if len(intent) > 1 and intent[0].isupper() and intent[1].islower() else intent
    return f"{head} until {lowered}.{fits}"


def fits_phase(project: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    """Whether the item belongs to the phase the Body is in; True when the phase is not known."""
    phase = phase_of(facts)
    return phase is None or phase in guards.item_phases(project)


# How a phase begins, and what it is called when an item belongs to it.
_PHASE_BEGUN = {"day": "Day has come", "dusk": "Dusk has begun", "night": "Night has fallen",
                "nether": "The Body is in the Nether, where there is no day or night",
                "end": "The Body is in the End, where there is no day or night"}
_PHASE_NAMES = {"day": "the day", "dusk": "dusk", "night": "the night", "nether": "the Nether", "end": "the End"}


def phase_change_sentence(project: Mapping[str, Any], facts: Mapping[str, Any]) -> str | None:
    """Said in a running item's frames when the phase the Body is in is not
    one the item belongs to: "Dusk has begun; this work belongs to the day."
    In the Overworld it names the item's Overworld phases (else the other
    dimensions it belongs to); in the Nether or the End, the Overworld or the
    other dimension. A fact; Decision chooses what follows."""
    phase = phase_of(facts)
    if phase is None or not isinstance(project, Mapping):
        return None
    phases = guards.item_phases(project)
    if phase in phases:
        return None
    overworld = [name for name in ("day", "dusk", "night") if name in phases]
    if phase in ("nether", "end"):
        names = ["the Overworld"] if overworld else [_PHASE_NAMES[name] for name in ("nether", "end") if name in phases]
    else:
        names = [_PHASE_NAMES[name] for name in (overworld or [name for name in ("nether", "end") if name in phases])]
    if not names:
        return None
    return f"{_PHASE_BEGUN[phase]}; this work belongs to {' and '.join(names)}."


def phase_options(facts: Mapping[str, Any], running: str) -> dict[str, str]:
    """In a running item's frame whose phase it does not belong to: the items
    of the phase the Body is in that the idle frame would offer now, worded
    as leaving the running work for them. Decision chooses; the program
    switches nothing by itself."""
    profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
    project = next((item for item in profile.get("projects") or ()
                    if isinstance(item, Mapping) and str(item.get("id")) == str(running)), None)
    if project is None or phase_change_sentence(project, facts) is None:
        return {}
    out: dict[str, str] = {}
    from minebot.app.ledger import chosen_need

    projects = {str(item.get("id")): item for item in profile.get("projects") or () if isinstance(item, Mapping)}
    for key, text in ladder_options(facts, profile).items():
        if key == f"need_{running}":
            continue
        other = projects.get(chosen_need(key) or "")
        mine, theirs = work_role(project), work_role(other) if other is not None else None
        if theirs is not None and theirs != mine and admission(theirs, mine) != "take":
            # Between one owner's items the phase picks; across owners the one table does:
            # the Body's floor work is never offered in place of the Agent's own item, which puts it down.
            continue
        out[key] = text if text.startswith("Leave what I am doing") else (
            f"Leave what I am doing and {text[0].lower()}{text[1:]}")
    return out


def ladder_verdict(project: Mapping[str, Any], facts: Mapping[str, Any]) -> str | None:
    """What the program found when it checked an item's where on the frame's facts; None without one."""
    return guards.verdict(project.get("where"), facts)


def ladder_can_start(project: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    reading = ladder_verdict(project, facts)
    return reading == guards.HOLDS if project.get("require_where") else reading != guards.DOES_NOT_HOLD


CHECKED_HOLDS = "Its condition was checked and holds now"


def checked_option(project: Mapping[str, Any], where: str, when: str) -> str:
    """An item whose where was checked and holds: the "until" form, with the
    check said in place of "It fits when"."""
    text = until_option(project, where, "")
    return f"{text} {CHECKED_HOLDS}: {when}." if when else f"{text} {CHECKED_HOLDS}."


def set_aside_option(stop: str) -> str:
    """An Agent ladder item may be set aside instead of handed back."""
    return f"{stop} and set this work aside for now; tell the Agent."


def daylight_phase(clock: Any) -> str | None:
    """"day", "dusk" or "night" from the Overworld clock (None when unknown)."""
    if not isinstance(clock, (int, float)) or isinstance(clock, bool):
        return None
    tick = clock % 24000
    # Phase describes daylight. Bed use is checked separately by sleep_window.
    return "day" if tick < 12000 or tick >= 23460 else "dusk" if tick < 13000 else "night"


# The Nether and the End have no day or night: the
# clock goes on there, but it says nothing about the place.
_DIMENSION_PHASES = {"minecraft:the_nether": "nether", "minecraft:the_end": "end"}
NO_DAYLIGHT_WORDS = {
    "nether": "There is no day or night in the Nether: the clock does not change it, and a bed explodes when "
              "it is used here.",
    "end": "There is no day or night in the End: the clock does not change it, and a bed explodes when it is "
           "used here.",
}


def phase_of(facts: Mapping[str, Any]) -> str | None:
    """The phase the Body is in: "nether" or "end" in those dimensions, where
    there is no day or night; elsewhere the Overworld's "day", "dusk" or
    "night" from the clock. A frame that does not say its dimension is read
    as the Overworld; None when the clock or the dimension is not known."""
    dimension = dimension_id(facts.get("dimension"))
    if dimension in _DIMENSION_PHASES:
        return _DIMENSION_PHASES[dimension]
    if dimension not in (None, "minecraft:overworld"):
        return None
    return daylight_phase(facts.get("time"))


def daylight_sentence(clock: Any, dimension: Any = None) -> str | None:
    """Day, dusk or night from the Overworld clock, the same words for the
    Agent and Decision; in the Nether and the End, that there is none."""
    elsewhere = _DIMENSION_PHASES.get(dimension_id(dimension) or "")
    if elsewhere:
        return NO_DAYLIGHT_WORDS[elsewhere]
    phase = daylight_phase(clock)
    return None if phase is None else {
        "day": "It is day.", "dusk": "It is dusk; night falls soon.", "night": "It is night."}[phase]


def dusk_notice(clock: Any) -> str | None:
    """What a player sees when the sun goes down: the clock, said as seen."""
    phase = daylight_phase(clock)
    if phase not in {"dusk", "night"}:
        return None
    tick = int(clock % 24000)
    if phase == "dusk":
        return (f"The sun is setting (time {tick}). Night falls at 13000, in about {round((13000 - tick) / 20)} "
                "seconds, and lasts until about 23460; hostile mobs spawn in the dark until then.")
    return (f"Night has fallen (time {tick}); it lasts until about 23460, and hostile mobs spawn "
            "in the dark until then.")


# One advance notice. The clock changes, not the default work permissions.
LATE_AFTERNOON_TICK = 10000


def evening_notice(clock: Any) -> str | None:
    """State the phase boundary without prescribing a schedule."""
    if daylight_phase(clock) != "day":
        return None
    tick = int(clock % 24000)
    if not LATE_AFTERNOON_TICK <= tick < 12000:
        return None
    return (f"Late afternoon (time {tick}). Sunset at 12000, night at 13000. "
            "Work can continue through the night unless restricted by a daylight condition.")


def dawn_notice(clock: Any) -> str | None:
    """What a player sees when the sun comes up: the clock, said as seen."""
    if daylight_phase(clock) != "day":
        return None
    tick = int(clock % 24000)
    return f"The sun is up (time {tick}). Sunset is at 12000, in about {round(((12000 - tick) % 24000) / 20)} seconds."


FURNACE_FACT_BLOCKS = 32.0


def known_furnaces(world: Mapping[str, Any], dimension: Any, position: Any, now: float) -> list[dict[str, Any]]:
    """Furnaces within FURNACE_FACT_BLOCKS that the Body has loaded or looked into, nearest first; empty ones too.

    Times are taken here, as seconds before ``now``, so a replayed frame says what the live one said."""
    here = _cell(position)
    where = dimension_id(dimension)
    if here is None or where is None:
        return []
    found = []
    for place in world.get("places") or ():
        furnace = place.get("furnace") if isinstance(place, Mapping) else None
        slots = furnace.get("slots") if isinstance(furnace, Mapping) else None
        if not isinstance(slots, Mapping) or place.get("gone"):
            continue
        if place.get("dimension") != where or _cell(place.get("pos")) is None:
            continue
        distance = math.dist([float(v) for v in place["pos"]], [float(v) for v in here])
        if distance > FURNACE_FACT_BLOCKS:
            continue
        loaded = furnace.get("loaded") if isinstance(furnace.get("loaded"), Mapping) else {}
        block = place.get("block") or "furnace"
        done, ready_in = (furnace_progress(block, slots, now - furnace["t"], loaded=bool(furnace.get("last_was_load")))
                          if isinstance(furnace.get("t"), (int, float)) else (None, None))
        found.append({
            "pos": list(place["pos"]), "block": block, "distance": round(distance),
            "slots": dict(slots), "put_in": dict(loaded.get("slots") or {}),
            "put_in_s_ago": round(now - loaded["t"]) if isinstance(loaded.get("t"), (int, float)) else None,
            "looked_s_ago": round(now - furnace["t"]) if isinstance(furnace.get("t"), (int, float)) else None,
            "not_looked_since": bool(furnace.get("last_was_load")),
            "empty": not (slots.get("input") or slots.get("output")),
            # At the block's pace from what was last seen in it (furnace.furnace_progress).
            "done_by_now": done, "ready_in_s": ready_in, "pace_s": smelt_seconds_per_item(block),
            "progress_estimated": True,
        })
    return sorted(found, key=lambda item: item["distance"])[:4]


def _minutes(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)):
        return "at a time not recorded"
    return "less than a minute ago" if seconds < 60 else f"{int(seconds // 60)} minutes ago"


def furnace_sentence(facts: Mapping[str, Any]) -> str | None:
    """What the furnaces near the Body hold, from the Body's own record.

    An emptied furnace is said too: with only the ones that hold something, a
    ladder item waiting for a furnace still fired in some replayed frames
    after the furnace was emptied; with "empty" said, in none, while it fired
    in most with things put in minutes ago and in nearly all with finished
    items."""
    furnaces = [item for item in facts.get("known_furnaces") or () if isinstance(item, Mapping)]
    if not furnaces:
        return None
    parts = []
    for item in furnaces:
        slot = lambda value: f"{value['count']} {value['item']}" if isinstance(value, Mapping) else ""
        cell = item.get("pos") or ["?", "?", "?"]
        head = f"{item.get('block')} at ({cell[0]}, {cell[1]}, {cell[2]}), {item.get('distance')} blocks away: "
        put = item.get("put_in") or {}
        text = head
        if item.get("empty"):
            parts.append(head + f"empty, looked into {_minutes(item.get('looked_s_ago'))}")
            continue
        if put.get("input"):
            fuel = f" with {slot(put['fuel'])}" if put.get("fuel") else ""
            text += f"{slot(put['input'])}{fuel} put in {_minutes(item.get('put_in_s_ago'))}, "
        if item.get("not_looked_since"):
            text += "not looked into since"
        else:
            slots = item.get("slots") or {}
            seen = [part for part in (f"{slot(slots.get('output'))} finished" if slots.get("output") else "",
                                      f"{slot(slots.get('input'))} not yet" if slots.get("input") else "") if part]
            text += f"looked into {_minutes(item.get('looked_s_ago'))}: " + ", ".join(seen)
        parts.append(text + _furnace_pace_words(item))
    return ("Furnaces near the Body, from the Body's own record (a furnace turns one item every 10 seconds, "
            "a smoker or a blast furnace one every 5, while the Body stays near): " + "; ".join(parts) + ".")


def _furnace_pace_words(item: Mapping[str, Any]) -> str:
    """What the furnace has finished by now and when the rest is, at its pace."""
    done, ready_in = item.get("done_by_now"), item.get("ready_in_s")
    if not isinstance(done, int) or not isinstance(ready_in, (int, float)):
        return ""
    if ready_in <= 0:
        return f"; at its pace all {done} are finished by now" if done else ""
    return f"; at its pace {done} are finished by now and the rest in about {round(ready_in)} seconds"


_NOT_CREATURES = frozenset({"player", "item", "experience_orb", "armor_stand", "item_frame", "painting", "boat"})


def animals_sentence(facts: Mapping[str, Any], limit: int = 6) -> str | None:
    """The creatures near the Body that are not hostile, by kind, nearest first.

    With frames that named hostile mobs only, the Agent wrote items
    such as "a cow, pig or chicken is within about 24 blocks" as the persona
    taught it, and no frame said whether one was: many idle frames offered
    such an item and none named an animal.
    A creature is an entity with health; dropped items are entities too and
    are not said here. An entity sample that holds none says so; no sample
    says nothing.
    """
    found = creatures_near(facts)
    if found is None:
        return None
    kinds: dict[str, list[tuple[float, Mapping[str, Any]]]] = {}
    for creature in found:
        kinds.setdefault(creature["name"], []).append((creature["dist"], creature["entity"]))
    if not kinds:
        return "No animal is in view."
    said = []
    for name, seen in sorted(kinds.items(), key=lambda entry: min(d for d, _ in entry[1]))[:limit]:
        distance, nearest = min(seen, key=lambda pair: pair[0])
        words = (f"{name}: {len(seen)}, the nearest {distance:.0f} blocks away" if len(seen) > 1
                 else f"{name}: 1, {distance:.0f} blocks away")
        if nearest.get("in_sight") is False:
            words += ", out of the Body's sight behind blocks"
        said.append(words)
    return "Animals and other harmless creatures near the Body: " + "; ".join(said) + "."


def entity_sample(facts: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    """The same read for conditions, programs and opportunities. An empty read supersedes the earlier one."""
    sample = next((facts[key] for key in ("nearby_entities", "entities", "entities_near")
                   if isinstance(facts.get(key), (list, tuple))), None)
    return [item for item in sample if isinstance(item, Mapping)] if sample is not None else None


def current_entities(facts: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    sample = entity_sample(facts)
    if sample is None:
        return None
    return [item for item in sample if item.get("alive") is not False
            and not (_number(item.get("health")) and item["health"] <= 0)]


def creatures_near(facts: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """The creatures of the entity sample that are not hostile, each with its
    kind, name, distance and entity; None when the frame has no sample. The
    animals sentence and checked conditions read the same list."""
    entities = current_entities(facts)
    if entities is None:
        return None
    found = []
    partial = False
    for item in entities:
        if item.get("hostile") or item.get("boss") or item.get("aggressive"):
            continue
        kind = str(item.get("entity_type", item.get("type", ""))).removeprefix("minecraft:")
        if not kind or kind in _NOT_CREATURES:
            continue
        distance = player_distance(item, facts)
        if distance is None or not _number(item.get("health")):
            partial = True
            continue
        found.append({"kind": kind, "name": str(item.get("name") or kind), "dist": distance, "entity": item})
    return None if partial and not found else found


def crops_sentence(facts: Mapping[str, Any]) -> str | None:
    """Crops within 12 blocks of the Body by kind, ripe or not, and bare farmland.

    harvest_and_resow ended not_mature far more often than it harvested;
    no frame said which crop was ripe, so an item could not wait
    for it. Said only where a crop or farmland is near.
    """
    crops = facts.get("crops")
    parts = []
    if isinstance(crops, Mapping):
        for kind, seen in crops.items():
            if not isinstance(seen, Mapping) or not seen.get("planted"):
                continue
            ripe = int(seen.get("ripe") or 0)
            words = f"{kind}: {int(seen['planted'])} growing, "
            if ripe:
                cell = _cell(seen.get("nearest_ripe"))
                away = f", {seen['dist']:.0f} blocks away" if isinstance(seen.get("dist"), (int, float)) else ""
                words += f"{ripe} ripe" + (f" (the nearest at {cell}{away})" if cell else "")
            else:
                words += "none ripe yet"
            parts.append(words)
    bare = facts.get("bare_farmland")
    if isinstance(bare, int) and bare > 0:
        parts.append(f"{bare} farmland block{'' if bare == 1 else 's'} with nothing planted")
    if not parts:
        return None
    return "Crops within 12 blocks: " + "; ".join(parts) + "."


def life_surroundings(facts: Mapping[str, Any]) -> dict[str, str]:
    """Daylight, nearby players and furnaces holding something, said the same way in idle and project frames."""
    state: dict[str, str] = {}
    daylight = daylight_sentence(facts.get("time"), facts.get("dimension"))
    if daylight:
        state["daylight"] = daylight
    bed = owned_bed_sentence(facts)
    if bed:
        state["bed"] = bed
    state.update(life_and_death_facts(facts))
    players = nearby_players(facts)
    if players:
        lines = []
        for player in players:
            distance = player_distance(player, facts)
            name = player.get("name") or player.get("id") or "a nearby player"
            lines.append(f"Player {name} is {distance:.0f} blocks away." if distance is not None
                         else f"Player {name} is in view.")
        state["players"] = " ".join(lines)
    animals = animals_sentence(facts)
    if animals:
        state["animals"] = animals
    crops = crops_sentence(facts)
    if crops:
        state["crops"] = crops
    furnaces = furnace_sentence(facts)
    if furnaces:
        state["furnaces"] = furnaces
    return state


def life_and_death_facts(facts: Mapping[str, Any]) -> dict[str, str]:
    """The dimension the Body is in, that it wears nothing when it wears nothing, and its
    latest death: when, where and in which dimension. Without them a frame just after a
    respawn read like the one before the death, and a Nether item ran in the Overworld
    on a Body with no armour."""
    said: dict[str, str] = {}
    if isinstance(facts.get("dimension"), str) and facts["dimension"]:
        said["dimension"] = f"The Body is in {dimension_words(facts['dimension'])}."
    if isinstance(facts.get("armor"), Mapping) and worn_words(facts) is None:
        said["worn"] = "nothing: no armour, and the off hand is empty"
    death = facts.get("last_death") if isinstance(facts.get("last_death"), Mapping) else None
    if death is not None and isinstance(death.get("age_s"), (int, float)):
        place = _position(death.get("position"))
        where = f" at {place}" if place else ""
        there = f" in {dimension_words(death['dimension'])}" if death.get("dimension") else ""
        said["last_death"] = f"The Body last died {_seconds_words(death['age_s'])} ago{where}{there}."
        if details := death_words(death.get("account") or {}):
            said["last_death"] += f" {details}."
    return said


def movement_sentence(facts: Mapping[str, Any]) -> str | None:
    """The legs as the Body holds them: Decision
    chooses hands and dodges knowing the legs keep going."""
    movement = facts.get("movement")
    if not isinstance(movement, Mapping) or movement.get("mode") != "keep_moving":
        return None
    centre = _position(movement.get("center"))
    radius = movement.get("radius")
    within = f" within {float(radius):g} blocks" if isinstance(radius, (int, float)) else ""
    words = f"The Body keeps moving around {centre}{within} (the Agent's setting); shots, eating and the shield do not stop it."
    if movement.get("held_by_action"):
        words += " The current action holds the legs; they go on when it ends."
    return words


def project_frame(state: Mapping[str, Any], options: Mapping[str, str],
                  facts: Mapping[str, Any], running: str | None = None) -> tuple[dict[str, Any], dict[str, str]]:
    """A running frame of the Agent's own project: the work frame, plus the
    life intention, daylight and players, and the option to put it down.
    When the phase the Body is in is not one the running item belongs to,
    that is said after the daylight, and the items of this phase are offered
    beside putting it down (phase_options)."""
    shown = dict(state)
    if facts.get("life_intent"):
        shown["life_intent"] = f"This is the idle-life intention: “{facts['life_intent']}”."
    shown.update(life_surroundings(facts))
    switch: dict[str, str] = {}
    if running is not None:
        profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
        project = next((item for item in profile.get("projects") or ()
                        if isinstance(item, Mapping) and str(item.get("id")) == str(running)), None)
        said = phase_change_sentence(project, facts) if project is not None else None
        if said:
            shown["phase_change"] = said
            switch = phase_options(facts, running)
    put_down = "Stop the current action and put the project down for now; go back to everyday life."
    if "call_agent" not in options:
        return shown, {**options, **switch, "put_down": put_down}
    ordered = {key: text for key, text in options.items() if key != "call_agent"}
    return shown, {**ordered, **switch, "put_down": put_down, "call_agent": options["call_agent"]}


def idle_state(facts: Mapping[str, Any], options: Mapping[str, str]) -> dict[str, Any]:
    """The idle frame's words, alongside the work-frame prose: what the Decision request (act_frame) takes of the
    Agent's words, and the successor preview's state."""
    state: dict[str, Any] = {}
    stance = stance_sentence(facts)
    if stance:
        state["agent_stance"] = stance
        moved = stance_moved_sentence(facts)
        if moved:
            state["stance_moved"] = moved
    state["body"] = _body_sentence(facts)
    if facts.get("life_intent"):
        state["agent_intent"] = f"This is the idle-life intention: “{facts['life_intent']}”."
    rules = agent_rules_sentence(facts)
    if rules:
        state["agent_rules"] = rules
    state.update(life_surroundings(facts))
    threats = _threat_sentence(facts)
    if threats:
        state["threats"] = threats
    if exchange := exchange_words(facts):
        state["exchange"] = exchange
    inventory = _inventory(facts)
    if inventory is not None:
        state["inventory"] = inventory_words(inventory)
    space = inventory_space(facts)
    if space:
        state["inventory_space"] = space
    hand = _main_hand(facts)
    if hand:
        state["main_hand"] = hand
    worn = worn_words(facts)
    if worn:
        state["worn"] = worn
    position = _position(facts.get("position", facts.get("pos")))
    if position:
        state["position"] = f"now at {position}."
    if movement_sentence(facts):
        state["movement"] = movement_sentence(facts)
    plan = agent_plan_sentence(facts, options)
    if plan:
        state["agent_plan"] = plan
    state["agent"] = agent_state_sentence(facts)
    if ids := {call_project(key) for key in options if key.startswith(PROJECT_CALL)}:
        from minebot.app import ledger
        state["authorized_work"] = [f"{n['id']}: {n['says'].rstrip('.')}. {n.get('when', '')} {ledger.need_words(n)}"
                                    for n in facts.get("needs") or ledger.needs_view(facts) if n["id"] in ids]
    if set(options) == {'stay'} and ('needs' in facts or facts.get('program_work') or facts.get('life_profile')):
        from minebot.app import ledger

        state['work_supply'] = ledger.supply_words(facts)
    return state


def successor_question(state: Mapping[str, Any], options: Mapping[str, str]) -> dict[str, Any]:
    """Use the idle facts to preview an item the continuation can actually start."""
    from minebot.app import ledger

    criteria = {}
    for key, text in options.items():
        if ledger.chosen_need(key) is not None or key.startswith(("resume_", PROJECT_CALL)):
            if text.startswith("Leave what I am doing and "):
                text = text.removeprefix("Leave what I am doing and ")
                text = text[:1].upper() + text[1:]
            criteria[key] = text
    criteria["stay"] = "Prepare no successor now. This does not wake the Agent."
    return {"state": dict(state), "questions": {"q": {
        "type": "choice",
        "instructions": "Choose what the Body should work on after the current item finishes. "
                        "Use the conditions and facts below. This choice only prepares the next item.",
        "criteria": criteria,
    }}}


def agent_plan_sentence(facts: Mapping[str, Any], options: Mapping[str, str]) -> str | None:
    """The offered ladder items as the Agent's plan, in its order.

    Keep the original order and let Decision judge which conditions currently hold.
    """
    parts = offered_plan_parts(facts, options)
    if not parts:
        return None
    return ("The Agent's plan for the Body, in its order: " + "; ".join(parts) + ". Decision chooses "
            "among jobs whose conditions hold now.")


def offered_plan_parts(facts: Mapping[str, Any], options: Mapping[str, str]) -> list[str]:
    """Public intent and conditions of the items actually offered, in order."""
    profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
    by_key = {f"need_{p['id']}": p for p in profile.get("projects") or ()
              if isinstance(p, Mapping) and p.get("id")}
    items = [by_key[key] for key in options if key in by_key]
    # From the offered items, so an item whose where does not hold, left out of
    # the options, is not listed as one the Body may work on now.
    return [plan_part(number, item, ladder_verdict(item, facts)) for number, item in enumerate(items, 1)]


def agent_state_sentence(facts: Mapping[str, Any]) -> str:
    """What the Agent is doing, so waiting for it is not read as the next step."""
    if facts.get("agent_thinking") is True:
        return "The Agent is thinking about its next step and does not need the Body to wait for it."
    return "The Agent is not directing the Body right now; the Body acts on its own."


# An age as _seconds_words says it inside an option ("ended 15 seconds ago", "in the last 3 minutes").
_AGE_WORDS = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:s|seconds?|minutes?) ago\b|\bin the last \d+ (?:seconds?|minutes?)\b"
)


def without_ages(value: Any) -> Any:
    """Text with growing age phrases removed so elapsed seconds do not change offer identity."""
    return _AGE_WORDS.sub("<age>", value) if isinstance(value, str) else value


def offer_identity(criteria: Mapping[str, str]) -> list[tuple[str, str]]:
    """The options as the same offer: their order and words with the ages taken out. An age grows every
    second; read into the identity, it made the same offer a new one and Decision was asked again each second."""
    return [(key, without_ages(text)) for key, text in criteria.items()]


def _seconds_words(seconds: float) -> str:
    whole = max(0, int(seconds))
    if whole < 120:
        return f"{whole} second{'' if whole == 1 else 's'}"
    return f"{whole // 60} minutes"


def stance_sentence(facts: Mapping[str, Any]) -> str | None:
    """The Agent's stance (life profile ``stance``) as the frame says it, with its age."""
    stance = facts.get("agent_stance")
    if not isinstance(stance, Mapping) or not isinstance(stance.get("text"), str) or not stance["text"].strip():
        return None
    age = stance.get("age_s")
    written = f"written {_seconds_words(age)} ago" if isinstance(age, (int, float)) else "written earlier"
    sentence = f"The Agent's reading of the situation, {written}: “{stance['text'].strip()}”"
    return sentence + (" " + stance["while_planning"] if stance.get("while_planning") else "")


def _blocked_sight(mob: Mapping[str, Any], *, moving: bool = False) -> str:
    if mob.get("eye_to_body_clear") is True:
        return f" The {mob['name']} is out of sight but has a clear line to part of the Body."
    if moving:
        return f" The {mob['name']} is out of the Body's sight behind blocks."
    return f" Blocks stand between the Body and the {mob['name']} here."


def behind_blocks_sentence(facts: Mapping[str, Any]) -> str:
    """Said with staying where the Body is, when the nearest hostile mob is out of
    its sight: a fact about the place. Sealed in a pit, a replayed frame chose
    engage every time and dug the Body out; with this sentence on the stay
    option it chose stay every time (engage's own wording changed nothing)."""
    near = hostiles(facts)
    if near and near[0].get("in_sight") is False:
        return _blocked_sight(near[0])
    return ""


def hold_option(facts: Mapping[str, Any], *, blocked_line: bool = False, say_cover: bool = True) -> str:
    """Staying put, offered in the danger branch under a stance (without one,
    a Body just woken at the spawn stayed in open danger) or while the Body
    is harmed now (harm_now): then it stops the current work until the harm
    ends. Said with what it costs where the place itself takes health."""
    harmed = harm_now(facts)
    # In an encounter the Body can also keep a position that has actually
    # broken a mob's line of sight. Other threats and costs stay in the frame.
    if not blocked_line and not stance_sentence(facts) and not harmed:
        return ""
    # A falling Body cannot stay where it is: once running frames carried the
    # fall (8ab4cea), staying would have stood beside cushion_fall.
    if isinstance(facts.get("fall"), Mapping):
        return ""
    # A melee mob already on the Body is no cover: staying lets it strike again.
    if melee_chasing(facts):
        return ""
    stay = STAY_PUT
    under = air_left_words(facts)
    if under:
        # Under water in its own shaft, "stay put" (blocks between it and a
        # creeper) was chosen frame after frame until it drowned: staying is
        # said with the air it costs.
        stay = stay.rstrip(".") + f", with its head under water: {under}."
    if head_inside_block(facts):
        stay += " Doing it, the Body stays with a block in its head, losing health every half second."
    elif hurt_here(facts) is not None:
        stay += " Doing it, the Body stays where it is losing health."
    if harmed:
        stay += HOLD_STOPS_WORK
    return stay + (behind_blocks_sentence(facts) if say_cover else "")


def water_options(facts: Mapping[str, Any], text: Callable[[str], str]) -> dict[str, str]:
    """The ways out of the water the Body is in, each said with what it costs
    (Body fact ``water_mobility``): the blocks of water up to air, the blocks
    to the shore and the air left. Surfacing keeps the Body in the water; only
    the shore puts it on dry ground. Breathing when the air runs low is the
    Body's own reflex and no option."""
    water = facts.get("water_mobility")
    if not isinstance(water, Mapping):
        return {}
    options: dict[str, str] = {}
    dangerous = water_air_danger(facts) or water_flow_hazard(facts)
    if not dangerous:
        return options
    under = water.get("eyes_underwater") is True
    air = air_left_words(facts) if under else ""
    to_air = water.get("air_way_blocks")
    if under and _number(to_air):
        options["swim_up"] = text(f"swim up and hold the head in the air, staying in the water: {to_air:g} blocks of water"
                                  f" to air{'; ' + air if air else ''}.")
    dig = water.get("dig_to_air")
    if under and isinstance(dig, Mapping) and _cell(dig.get("air")) and _number(dig.get("blocks")) and dig['blocks'] > 0:
        took = f", about {float(dig['dig_s']):g} seconds of breaking" if _number(dig.get("dig_s")) else ""
        options["dig_to_air"] = text(f"dig up through {dig['blocks']:g} blocks to the air at {_cell(dig.get('air'))}"
                                     f"{took}{'; ' + air if air else ''}.")
    shore = _cell(water.get("exit"))
    if shore:
        blocks = water.get("exit_blocks")
        far = f", {float(blocks):g} blocks away" if _number(blocks) else ""
        options["go_ashore"] = text(f"swim to the shore at {shore}{far} and stand on dry ground{'; ' + air if air else ''}.")
    return options


def _underwater_air_protected(facts: Mapping[str, Any]) -> bool:
    effects = facts.get("effects")
    return facts.get("creative") is True or has_effect(effects, "water_breathing") or has_effect(effects, "conduit_power")


def _air_seconds(air: float) -> int:
    return max(1, round(air / AIR_PER_SECOND))


def air_left_words(facts: Mapping[str, Any]) -> str:
    """How long the air lasts while the head is under water; empty when the Body breathes."""
    air = facts.get("oxygen")
    if not _number(air) or not water_air_danger(facts) or breathing(facts) or _underwater_air_protected(facts):
        return ""
    if air <= 0:
        return "its air is gone and it loses health every second"
    return f"its air runs out in about {_air_seconds(air)} seconds, then it loses health every second"


def chosen_option_text(choice: str, facts: Mapping[str, Any]) -> str:
    """The words a protective choice was offered with, read from these facts."""
    return protective_options(facts).get(choice) or DEFAULT_ACTION_INTENTS.get(choice, choice)


def arena_dodge(target: Mapping[str, Any], facts: Mapping[str, Any]) -> dict[str, Any] | None:
    """Use the short sidestep only when there is no measured group escape leg."""
    if not target.get("arena_wide_pursuit"):
        return None
    plan = protection_plan("move_away", {"from_hostiles": True}, facts)
    if not plan.get("reason") and _cell(plan.get("to")):
        return None
    pos = _point(target.get("pos"))
    reach = mob_facts.dodge_reach(target)
    if pos is None or not reach:
        return None
    return {"danger_pos": list(pos), "min_distance": reach + DODGE_MARGIN,
            "threat_id": target.get("id"), "threat_kind": str(target.get("type") or target.get("name"))}


def cannot_carry_out(action: tuple[str, Mapping[str, Any]], facts: Mapping[str, Any]) -> str | None:
    """Why this protective action cannot be carried out from these facts, as a
    fact; None when it can or the facts do not say.

    A dodge from one creature (move_away with threat_id) ends where the Body
    can step: a stand along the native step rays on its level, at most
    DODGE_STEP_REACH blocks off, as the Body's own dodge looks for it. With no
    such stand at the dodge's distance, or with the Body already beyond it,
    the dodge cannot take the Body out of the creature's reach. A meal may
    no longer be in hand since it was offered. Other actions are bound only when they can start, and
    a run from every hostile finds its way leg by leg.
    """
    tool, arguments = action
    if tool == "consume_item" and (item := arguments.get("item")):
        if full_prevents_eating(str(item), facts.get("food")):
            return f"Already full. Cannot eat {item}."
        usable = facts.get("inventory_usable")
        if not isinstance(usable, Mapping) and facts.get("inventory_complete") is True:
            usable = _inventory(facts)
        name = str(item).removeprefix("minecraft:")
        if isinstance(usable, Mapping) and not (usable.get(name) or usable.get(f"minecraft:{name}")):
            return f"No {item} available to eat."
    if tool != "move_away" or not arguments.get("threat_id"):
        return None
    danger, here = _point(arguments.get("danger_pos")), _point(facts.get("position", facts.get("pos")))
    need, steps = arguments.get("min_distance"), facts.get("steps")
    if danger is None or here is None or not isinstance(need, (int, float)) or not isinstance(steps, list):
        return None
    name = str(arguments.get("threat_kind") or "creature").removeprefix("minecraft:").replace("_", " ")
    now = math.dist(here, danger)
    if now >= need:
        return f"The Body is already {now:.0f} blocks from the {name}, beyond the {need:.0f} blocks a dodge runs to."
    if any(math.dist(stand, danger) >= need for stand in dodge_stands(facts) or ()):
        return None
    return (f"No stand the Body can step to is {need:.0f} blocks from the {name}: its steps go at most "
            f"{DODGE_STEP_REACH} blocks and the {name} is {now:.0f} blocks away.")


def dodge_stands(facts: Mapping[str, Any]) -> list[tuple[float, float, float]] | None:
    """Where a dodge from one creature can end, as the Body's own dodge walks
    (threat_reach.dodge_paths); None when the steps or the Body's place are
    not known. Empty on a column's top: offered there, the dodge was chosen
    again and again, each time ending where it began."""
    here = _point(facts.get("position", facts.get("pos")))
    if here is None or not isinstance(facts.get("steps"), list):
        return None
    origin = tuple(math.floor(value) for value in here)
    return [(x + .5, float(y), z + .5) for x, y, z in dodge_paths(origin, facts)]


def nearest_hostile_words(facts: Mapping[str, Any]) -> str:
    near = hostiles(facts)
    if not near:
        return "no hostile mob in view"
    return f"the nearest hostile mob, {near[0]['name']}, {near[0]['dist']:.0f} blocks away"


def moved_since_sentence(chosen_at: Any, now: Any, seconds: float | None) -> str | None:
    """How far the Body has gone since its current action was chosen: measured, not judged."""
    since = "Since the current action was chosen" + (
        f" {_seconds_words(seconds)} ago" if isinstance(seconds, (int, float)) else "")
    return _moved_words(since, chosen_at, now)


def stance_moved_sentence(facts: Mapping[str, Any]) -> str | None:
    """How far the Body is from where it stood when the reflex layer first read
    the stance: measured, not judged, and said only when that place is known.

    A stance that said the Body was mining in its shaft was still read
    minutes later, with the Body on the surface far away; the age alone did
    not say that it had gone, and coordinates are not compared reliably."""
    stance = facts.get("agent_stance")
    if not isinstance(stance, Mapping):
        return None
    return _moved_words("Since the Agent wrote its reading", stance.get("written_pos"),
                        facts.get("position", facts.get("pos")))


def _moved_words(since: str, chosen_at: Any, now: Any) -> str | None:
    start, here = _point(chosen_at), _point(now)
    if start is None or here is None:
        return None
    dx, dy, dz = (here[0] - start[0]), (here[1] - start[1]), (here[2] - start[2])
    total = math.sqrt(dx * dx + dy * dy + dz * dz)
    if total < 1.0:
        return f"{since}, the Body has not moved."
    blocks = lambda value: f"{value:.0f} block{'' if round(value) == 1 else 's'}"
    parts = []
    if abs(dy) >= 1.0:
        parts.append(f"{blocks(abs(dy))} {'up' if dy > 0 else 'down'}")
    across = math.hypot(dx, dz)
    if across >= 1.0:
        parts.append(f"{blocks(across)} across")
    return f"{since}, the Body has moved {blocks(total)}" + (f": {' and '.join(parts)}" if parts else "") + "."


def stance_check_question(facts: Mapping[str, Any], *, chosen_at: Any = None,
                          chosen_s_ago: float | None = None, since_written: bool = False) -> dict[str, Any] | None:
    """Whether the Agent's stance still holds while a protective action runs.

    The stance, the body, the nearest threat, the place and how far the Body
    has moved since the action was chosen. Not the action's own words: beside
    "fight the creeper 19 blocks away" a Body still in its sealed pocket was
    read as having left it nearly every time; without them and with the
    distance said, a replay read still-in-place seconds as holding and the
    climb out of the shaft as broken.

    ``since_written`` asks it outside protection, when the Body has moved, been
    hurt or seen day turn to night or back since the reading was last judged:
    then the time of day and how far the Body is from where the reading was
    written are said in place of the action's own movement, since end
    conditions are written in those terms ("until daylight", "if the Body
    leaves the shaft")."""
    stance = stance_sentence(facts)
    if not stance or dead(facts):
        return None
    state: dict[str, Any] = {"agent_stance": stance}
    ends = facts.get("agent_stance", {}).get("ends_where")
    if guards.verdict(ends, facts) == guards.HOLDS:
        state["stance_end_checked"] = ("The end condition the Agent wrote with its reading was checked and is met "
                                       "now.")
    state["body"] = _body_sentence(facts)
    if since_written:
        daylight = daylight_sentence(facts.get("time"), facts.get("dimension"))
        if daylight:
            state["daylight"] = daylight
    state["threats"] = _threat_sentence(facts)
    now = facts.get("position", facts.get("pos"))
    position = _position(now)
    if position:
        state["position"] = f"now at {position}."
    moved = stance_moved_sentence(facts) if since_written else moved_since_sentence(chosen_at, now, chosen_s_ago)
    if moved:
        state["stance_moved" if since_written else "movement_since_chosen"] = moved
    return {"state": state, "questions": {"k": copy.deepcopy(STANCE_CHECK)}}


def stance_check_choice(raw: Mapping[str, Any] | None) -> str | None:
    answers = raw.get("answers") if isinstance(raw, Mapping) else None
    answer = answers.get("k") if isinstance(answers, Mapping) else None
    choice = answer.get("choice") if isinstance(answer, Mapping) else None
    return choice if choice in STANCE_CHECK["criteria"] else None


# The Strands Decider says a result is "shown" more readily than the model these frames were first written for:
# replayed on live frames, it said so while raw food was still carried. Its "shown" counts only above this
# probability.
EAGER_MODEL_PREFIX = "strands-decider"
SHOWN_AT_LEAST = 0.85
# A hostile mob this close stands for danger in the idle loop's pacing: within twelve blocks in the Body's sight,
# or within four blocks at all.
CLOSE_IN_SIGHT_BLOCKS = 12.0
CLOSE_ANY_BLOCKS = 4.0


# A melee-capable hostile in attack mode this close is on the Body: staying put
# trades health for nothing, so stay_put is not offered while one is here.
MELEE_CHASE_BLOCKS = 8.0


def melee_chasing(facts: Mapping[str, Any] | None) -> bool:
    """A hostile mob is in melee contact, or melee-capable, aggressive and within a few strides."""
    if not isinstance(facts, Mapping):
        return False
    # The walk can round a corner even while the eye ray is blocked.
    cell = exposure.here(facts)
    if cell and any(src.way == "melee" and not src.estimated for src in cell.within(2.0)):
        return True
    for mob in hostiles(facts):
        if mob_facts.within_blow(mob):
            return True
        dist = mob.get("dist")
        if (mob_facts.melee_reach(mob) > 0 and mob.get("aggressive") is True
                and isinstance(dist, (int, float)) and not isinstance(dist, bool)
                and 0 <= dist <= MELEE_CHASE_BLOCKS
                and mob.get("eye_to_body_clear", mob.get("in_sight")) is not False
                and mob.get("approaching") is not False):
            return True
    return False


def close_threat(facts: Mapping[str, Any] | None) -> bool:
    """A hostile mob within twelve blocks in the Body's sight, or within four
    blocks; or a block in the Body's head, which harms it as surely."""
    if not isinstance(facts, Mapping):
        return False
    if head_inside_block(facts):
        return True
    return any(mob["dist"] <= CLOSE_ANY_BLOCKS
               or (mob["dist"] <= CLOSE_IN_SIGHT_BLOCKS and mob.get("in_sight") is not False)
               for mob in hostiles(facts))


def _probability(raw: Mapping[str, Any] | None, name: str, option: str) -> float | None:
    if not (isinstance(raw, Mapping) and str(raw.get("model") or "").startswith(EAGER_MODEL_PREFIX)):
        return None
    answers = raw.get("answers")
    answer = answers.get(name) if isinstance(answers, Mapping) else None
    probabilities = answer.get("probabilities") if isinstance(answer, Mapping) else None
    value = probabilities.get(option) if isinstance(probabilities, Mapping) else None
    return float(value) if isinstance(value, (int, float)) else None


@dataclass(frozen=True)
class FrameChoice:
    """One answer of a frame as its dispatch reads it. branch is the question that gave the choice:
    "p" a protective act taken on danger the facts show, "q" ordinary work, None no valid answer.
    evidence is the danger the choice was taken on: the frame's facts (act_frame.choice), the harm an
    offline fallback read, or, inside a protective episode, the harm that still lasts
    (body_loop.in_episode); None for ordinary work. target is the entity a fight was chosen against.
    bound_act is the call the choice compiles to on that frame's facts. Which role takes the Body is
    read from evidence alone (body_loop.holder_of), never from the act's name."""

    choice: str
    branch: str | None = None
    purpose: str = ""
    frame_id: str | None = None
    bound_act: tuple[str, dict[str, Any]] | None = None
    evidence: Mapping[str, Any] | None = None
    target: str | None = None
    # Present when the answer came from an encounter-level mode question.
    # It lets BodyLoop apply the mode to the existing owner without compiling
    # a second melee, retreat, or eat call.
    encounter_id: str | None = None
    # Only ordinary Agent calls have this binding. Keep it out of the model request.
    source_rule: Mapping[str, Any] | None = None
    walk_from: str | None = None
    retry_of: str | None = None
    decision_health: float | None = None

    def traced(self) -> dict[str, Any]:
        """What the dispatch this answer leads to records of it: the question, the frame and whether
        danger evidence came with it, so a protective write is traced back to its evidence."""
        return {"choice": self.choice, "branch": self.branch, "purpose": self.purpose,
                "frame_id": self.frame_id, "evidence": self.evidence is not None, "target": self.target,
                **({"retry_of": self.retry_of} if self.retry_of else {}),
                **({"walk_from": self.walk_from} if self.walk_from else {}),
                **({"encounter_id": self.encounter_id} if self.encounter_id else {})}


UNKNOWN = FrameChoice("unknown")


def q_choice(raw: Mapping[str, Any] | None, questions: Mapping[str, Any], *, purpose: str = "",
             frame_id: str | None = None) -> FrameChoice:
    """The answer to a plain work question (q), one of its offered options or unknown."""
    answers = raw.get("answers") if isinstance(raw, Mapping) else None
    answer = answers.get("q") if isinstance(answers, Mapping) else None
    choice = answer.get("choice") if isinstance(answer, Mapping) else None
    allowed = (questions.get("q") or {}).get("criteria") or {}
    return FrameChoice(choice, "q", purpose, frame_id) if isinstance(choice, str) and choice in allowed else UNKNOWN


# Facts that can show an intent.  The 4B single-pass Decision compares an
# intent with them correctly only when nothing else is in view: the progress
# line ("inventory changed: oak_log +3") reads as "done" to it, and so do the
# task and the call text.
_DONE_FACTS = ("inventory", "main_hand", "position")


def done_question(state: Mapping[str, Any], intent: str) -> dict[str, Any]:
    """Whether running work has reached its intent, asked in its own request
    with only the facts the intent can be checked against."""
    small: dict[str, Any] = {"agent_intent": f"The Agent wants the following result: “{intent}”."}
    small.update({key: state[key] for key in _DONE_FACTS if state.get(key)})
    if state.get("construction_evidence"):
        small["construction_evidence"] = state["construction_evidence"]
    return {"state": small, "questions": {"a": {"type": "choice", "instructions": (
        "Do the observed facts already verify every part of the requested result?"
    ), "criteria": {
        "shown": f"Yes: the facts above already show “{intent}”.",
        "not_shown": f"No: the facts above do not show all of “{intent}” yet.",
    }}}}


def return_place_question(*, work_call: str, intent: str, before: Any, now: Any) -> dict[str, Any] | None:
    """Whether danger stopped the work again where it stopped it before the
    Body last went back.  The 4B Decision compares two places well but not
    a count of interruptions; whether to risk going back again is then the
    Agent's."""
    before_at, now_at = _position(before), _position(now)
    if not before_at or not now_at:
        return None
    return {"state": {
        "agent_intent": f"The earlier work was for: “{intent}”." if intent else f"The earlier work was {work_call}.",
        "last_return": f"Before the Body last went back to {work_call}, danger stopped it at {before_at}.",
        "this_interruption": f"Now danger has stopped it again at {now_at}.",
    }, "questions": {"r": {"type": "choice", "instructions": (
        "Compare the two places. Did danger stop the work again at about the same place?"
    ), "criteria": {
        "same": "Yes: about the same place as before the last return.",
        "different": "No: somewhere else.",
    }}}}


def same_place_sentence(work_call: str, before: Any) -> str:
    """Decision read that danger stopped the work again where it stopped it
    before the Body last went back: said in the next frame."""
    before_at = _position(before)
    where = f" ({before_at})" if before_at else ""
    return (f"Before the Body last went back to {work_call}, danger stopped it at about this same place{where}; "
            "now danger has stopped it here again.")


def return_place_choice(raw: Mapping[str, Any] | None) -> str | None:
    answers = raw.get("answers") if isinstance(raw, Mapping) else None
    answer = answers.get("r") if isinstance(answers, Mapping) else None
    choice = answer.get("choice") if isinstance(answer, Mapping) else None
    return choice if choice in {"same", "different"} else None


def done_choice(raw: Mapping[str, Any] | None) -> str | None:
    """"shown" / "not_shown", or None when there is no valid answer."""
    answers = raw.get("answers") if isinstance(raw, Mapping) else None
    answer = answers.get("a") if isinstance(answers, Mapping) else None
    choice = answer.get("choice") if isinstance(answer, Mapping) else None
    if choice == "shown":
        probability = _probability(raw, "a", "shown")
        if probability is not None and probability < SHOWN_AT_LEAST:
            return "not_shown"
    return choice if choice in {"shown", "not_shown"} else None


__all__ = [
    "PROTECTIVE", "FrameChoice", "UNKNOWN", "VitalWindow", "after_default_options", "attempt_lines", "call_text", "q_choice",
    "protecting_options", "PROTECTION_FACTS", "inside_block_cells", "head_inside_block", "inside_block_sentence",
    "RULE_PREFIX", "NEAREST_HOSTILE", "protection_state", "running_seal", "is_protective", "agent_rules", "bind_rule_arguments", "rule_action",
    "rule_options", "agent_rules_sentence",
    "frame_options", "frame_state", "hostiles", "just_hurt",
    "idle_options", "idle_state", "successor_question", "ladder_options", "fits_phase", "phase_of", "phase_change_sentence",
    "phase_options", "seen_target", "NO_DAYLIGHT_WORDS", "evening_notice", "LATE_AFTERNOON_TICK", "set_aside_option", "done_question", "done_choice", "harm_now",
    "return_place_question", "return_place_choice", "same_place_sentence",
    "run_account_sentence", "stop_words",
    "with_last_endings", "on_the_way_sentence", "settle_item_sentence", "withheld_words", "withheld_option_sentence",
    "result_sentence", "changed_nothing_said_once",
    "STAY_PUT", "STANCE_CHECK", "stance_sentence", "hold_option", "chosen_option_text", "cannot_carry_out",
    "nearest_hostile_words", "moved_since_sentence", "stance_check_question", "stance_check_choice",
    "stance_moved_sentence", "LADDER_OPTION_FORMS", "ladder_option_form", "intent_is_action", "until_option",
    "ladder_verdict", "checked_option", "CHECKED_HOLDS", "plan_part", "creatures_near",
]
