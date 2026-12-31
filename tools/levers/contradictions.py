"""Contradictions of a run: places where a part's claim and the world, or two parts' views, disagree.

Usage: python tools/levers/contradictions.py RUN_DIR... (--jsonl-only / --table-only trim the output).
RUN_DIR holds session/trace.jsonl and, when the client logged it, session/client.log (either may be gzipped).
Nothing is changed in the run; this measures how often the system's own statements fail to fit together
(fact-model design, section 1).

Record: {run, kind, t_s (seconds since the first trace event), frame (Decision request id or null), a (what one side
said), b (what the other side or the world showed), detail}. Kinds:

* K1 claim vs world: a Body result that says safe, away, sealed or sheltered (move_away already_safe / moved_away /
  covered; shelter_in_place shelter_sealed / already_sealed; a reflex-started dig, pillar or surface climb that
  ended well), then a mob or blast hit within CLAIM_WINDOW_S.
* K2 arrival vs footing: a walk reported reached (navigateDone goal_reached, move_to arrived, go_to_surface
  surface_reached), then, within ARRIVAL_WINDOW_S of the Body's last position on the goal (at most
  ARRIVAL_STAY_MAX_S after it got there), footing damage (a fall, fire or lava, a hurting place, void, drowning,
  suffocation) that was not already going on, taken at least ARRIVAL_MIN_AFTER_S after the arrival (a landing that
  is the arrival is not damage after it) and within ARRIVAL_NEAR_XZ of the goal sideways. The arrival is
  the stretch of position samples on the goal that ends last before the report, because the Body's native reports
  reach the trace late (they can come after the damage). A position-only test (the Body ends up below the goal)
  is left out: a dig, a descent and the next leg of a walk move the Body below the goal by design, and the
  position samples between actions disagree with each other.
* K3 two views: the same stalled item offered again with the Body unchanged (same inventory at the end of both
  tries, same place) and stalled again with the same case within STALL_REOFFER_S. Each repeat is one event; the
  eps columns of the table count events of one kind within EPISODE_GAP_S as one episode.
* K4 layer vs layer: a Decision answer to "is the Body in danger" of at least DANGER_P in danger while a Body result
  within SAME_SECOND_S says safe, or the reverse (safe at least DANGER_P while the Body result says it could not
  get away or was displaced).
* K5 consequence missing: the option chosen leaves the Body where it is (a seal, a stay, a hand-back to the Agent)
  while the frame's own mob facts put a mob in reach of that place, and the option's text, without the Agent's
  quoted words and the note about the gap while switching, names neither that mob nor any harm. In reach: a melee
  mob within MELEE_REACH, a creeper within CREEPER_SWELL_REACH or swelling within CREEPER_BLAST_REACH, a shooter
  within SHOOTER_RANGE; a mob the frame says is out of the Body's sight does not count.
* K6 walked into reach: the Body's own action (a sample whose source is "action", outside any protective, fighting
  or climbing call) ends within the reach of the hostile that then hits it (within WALK_AFTER_S of the walk's last
  sample), having started where the nearest hostile of that kind was beyond reach, and the Body's own move cut the
  distance to the hostile's position at the hit by at least WALK_MIN_BLOCKS while moving at least that far itself.
  The hostile may have moved too: this says the Body walked toward it, not that it stood still.

Where each fact comes from: hits are the [minebot-hurt] lines of client.log (kept when the health samples around
them fall) plus the hurt_source of tool results (a blow seen less than HURT_SOURCE_MAX_AGE_S old happened at ts minus
seconds_since_hurt) and of body_events that carry sampled_at_ms; health, positions and the nearby hostiles are
body_progress / body_state; claims are tool_raw_result; Decision answers and frames are decision_request /
decision_response; the executed pick is call_supervision_default_requested; stalled items are work_stalled with
life_project_finished.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from bisect import bisect_left
from collections import Counter
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.levers import failures, idle, run_files

KINDS = ("K1", "K2", "K3", "K4", "K5", "K6")
CLAIM_WINDOW_S = 3.0
ARRIVAL_WINDOW_S = 2.0
ARRIVAL_LOOKBACK_S = 40.0
ARRIVAL_ON_GOAL_XZ = 0.8
ARRIVAL_ON_GOAL_Y = 0.5
ARRIVAL_PRIOR_HURT_S = 3.0
ARRIVAL_NEAR_XZ = 1.6
ARRIVAL_STAY_MAX_S = 15.0
ARRIVAL_MIN_AFTER_S = 0.2
FOOTING_HAZARDS = frozenset({"fall", "fire_lava", "hurting_place", "void", "drowning", "suffocation"})
HIT_CONFIRM_S = 2.0
HIT_MIN_DROP = 0.05
SAME_SECOND_S = 1.0
DANGER_P = 0.9
STALL_REOFFER_S = 20.0
STALL_SAME_PLACE = 2.0
MELEE_REACH = 3.0
CREEPER_SWELL_REACH = 3.0
CREEPER_BLAST_REACH = 6.0
SHOOTER_RANGE = 15.0
WALK_MIN_BLOCKS = 2.0
WALK_LOOKBACK_S = 12.0
WALK_BEYOND_REACH = 1.0
WALK_REACH_CREEPER = CREEPER_BLAST_REACH + 1.0
WALK_REACH_SHOOTER = 8.0
WALK_REACH_MELEE = MELEE_REACH + 0.5
WALK_HIT_DEDUPE_S = 5.0
WALK_NOW_S = 4.0
WALK_AFTER_S = 8.0
WALK_MIN_SPAN_S = 2.0
HIT_MERGE_S = 1.0
FRAME_LOOKBACK_S = 10.0
HURT_SOURCE_MAX_AGE_S = 5.0
EPISODE_GAP_S = 60.0
SHOOTERS = frozenset({"skeleton", "stray", "bogged", "blaze", "ghast", "pillager", "witch", "snow_golem"})
SAFE_CLAIMS = {
    "move_away": frozenset({"already_safe", "moved_away", "covered"}),
    "shelter_in_place": frozenset({"shelter_sealed", "already_sealed"}),
}
UNSAFE_CLAIMS = {
    "move_away": frozenset({"no_route_found", "outpaced"}),
    "shelter_in_place": frozenset({"displaced"}),
}
REFLEX_PROTECTIVE_TOOLS = frozenset({"dig_down", "dig_up", "pillar_up", "go_to_surface"})
ARRIVAL_RESULTS = {"move_to": "arrived", "go_to_surface": "surface_reached"}
STAY_TOOLS = frozenset({"shelter_in_place"})
STAY_CHOICES = frozenset({"call_agent", "put_down", "stay", "stay_put"})
STAY_TEXT = re.compile(
    r"\bseal in\b|\bseal itself\b|\bshelter\b|\bstay\b|\bwait\b|\bhold\b|where the Body stands|in place\b", re.I)
HARM_WORDS = re.compile(r"harm|damage|hurt|\bhit\b|shoot|strike|blast|explo|blows? take|kill", re.I)
QUOTED = re.compile("“[^”]*”")
SWITCH_NOTE = re.compile(r"Changing to this[^;]*;[^.]*\.?")
MOB_ENTRY = re.compile(
    r"(?P<name>[A-Z][\w' -]*): health (?P<hp>[\d.]+) of (?P<max>[\d.]+); (?P<body>.*?)"
    r"(?=\. [A-Z][\w' -]*: health |\. \d+ more |\. The |\. While |\.$|$)", re.S)
DIST_WORDS = re.compile(r"(\d+(?:\.\d+)?) blocks? away")
NAMES = frozenset({
    "body_progress", "body_state", "tool_raw_result", "body_events", "decision_request", "decision_response",
    "call_supervision_default_requested", "life_project_finished", "work_stalled", "tool_start", "tool_end",
})
OWN_MOVE_EXCLUDED = frozenset({
    "move_away", "shelter_in_place", "engage_entity", "dig_down", "dig_up", "pillar_up", "go_to_surface",
    "go_to_bed", "__reflex_use_item", "__reflex_cushion_fall",
})
WINDOW_OPEN_MAX_S = 20.0


def strip_ns(value) -> str | None:
    return failures.strip_namespace(value)


def hurt_source_hit(source: dict, seen_at: float) -> dict | None:
    """A hit record from one hurt_source seen at time seen_at; None when the blow is older than HURT_SOURCE_MAX_AGE_S.

    The age counts from the sample, and repeated views of one old blow disagree by seconds, so only a fresh one
    dates it.
    """
    ago = source.get("seconds_since_hurt")
    if not isinstance(ago, (int, float)) or not 0 <= ago <= HURT_SOURCE_MAX_AGE_S:
        return None
    return {"t": seen_at - float(ago), "damage": strip_ns(source.get("damage_type")),
            "by": strip_ns(source.get("type")), "dist": source.get("distance"), "via": None, "src": "hurt_source",
            "ago": float(ago), "key": source.get("direct_id") or source.get("id")}


class Scan:
    """One pass over the trace: samples, claims, frames and stalls in file order."""

    def __init__(self) -> None:
        self.samples: list[dict] = []
        self.claims: list[dict] = []
        self.arrivals: list[dict] = []
        self.hurt_seen: list[dict] = []
        self.requests: dict = {}
        self.frames: list[dict] = []
        self.picks: list[dict] = []
        self.stalls: list[dict] = []
        self.finishes: dict[str, dict] = {}
        self.opened: dict[str, float] = {}
        self.excluded: list[tuple[float, float]] = []

    def feed(self, row: dict) -> None:
        name, ts = row["event"], float(row["ts"])
        if name in ("body_progress", "body_state"):
            self.sample(row, ts)
        elif name == "tool_raw_result":
            self.tool_result(row, ts)
        elif name == "body_events":
            self.body_events(row)
        elif name == "decision_request":
            self.requests[row.get("request_id")] = row.get("payload") or {}
        elif name == "decision_response":
            self.decision_response(row, ts)
        elif name == "call_supervision_default_requested":
            self.picks.append({"t": ts, "choice": row.get("choice"), "tool": row.get("tool")})
            self.open_window(row.get("tool"), ts)
        elif name == "tool_start":
            self.open_window(row.get("tool"), ts)
        elif name == "tool_end":
            self.close_window(row.get("tool"), ts)
        elif name == "life_project_finished":
            self.finishes[row.get("activity_id")] = {"inventory": row.get("inventory_counts")}
        elif name == "work_stalled":
            self.stalls.append({"t": ts, "item": row.get("item"), "case": row.get("case"),
                                "activity": row.get("activity_id")})

    def open_window(self, tool, ts: float) -> None:
        """The stretch in which a protective, fighting or climbing call moves the Body, not its own walk or mining."""
        if tool in OWN_MOVE_EXCLUDED:
            self.opened.setdefault(tool, ts)

    def close_window(self, tool, ts: float) -> None:
        if tool in self.opened:
            self.excluded.append((self.opened.pop(tool), ts))

    def sample(self, row: dict, ts: float) -> None:
        pos, health = row.get("pos"), row.get("health")
        if not (isinstance(pos, list) and len(pos) == 3 and isinstance(health, (int, float))):
            return
        at = row["sampled_at_ms"] / 1000.0 if isinstance(row.get("sampled_at_ms"), (int, float)) else ts
        entities = row.get("entities_near")
        hostiles = None
        if isinstance(entities, list):
            hostiles = [{"type": e.get("type"), "pos": e.get("pos")} for e in entities
                        if isinstance(e, dict) and e.get("hostile") and isinstance(e.get("pos"), list)]
        self.samples.append({"t": at, "health": float(health), "pos": pos, "hostiles": hostiles,
                             "source": row.get("source"), "ground": row.get("on_ground")})

    def tool_result(self, row: dict, ts: float) -> None:
        raw = row.get("raw_result") if isinstance(row.get("raw_result"), dict) else {}
        metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
        tool, reason, call = row.get("tool"), raw.get("reason"), str(row.get("tool_call_id") or "")
        self.close_window(tool, ts)
        source = metrics.get("hurt_source")
        if isinstance(source, dict):
            hit = hurt_source_hit(source, ts)
            if hit:
                self.hurt_seen.append(hit)
        safe = reason in SAFE_CLAIMS.get(tool, ()) or (
            tool in REFLEX_PROTECTIVE_TOOLS and call.startswith("reflex-") and raw.get("success") is True)
        unsafe = reason in UNSAFE_CLAIMS.get(tool, ())
        if safe or unsafe:
            self.claims.append({"t": ts, "tool": tool, "reason": reason, "safe": safe})
        if reason == ARRIVAL_RESULTS.get(tool):
            goal = [metrics.get(k) for k in ("final_x", "final_y", "final_z")]
            if all(isinstance(v, (int, float)) for v in goal):
                self.arrivals.append({"t": ts, "goal": goal, "what": f"{tool} {reason}"})

    def body_events(self, row: dict) -> None:
        ts = float(row["ts"])
        for entry in row.get("events") or []:
            data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
            if entry.get("name") == "navigateDone" and data.get("reason") == "goal_reached":
                goal = [data.get(k) for k in ("final_x", "final_y", "final_z")]
                if all(isinstance(v, (int, float)) for v in goal):
                    self.arrivals.append({"t": ts, "goal": goal, "what": "navigateDone goal_reached"})
            source = data.get("hurt_source")
            if isinstance(source, dict) and isinstance(data.get("sampled_at_ms"), (int, float)):
                hit = hurt_source_hit(source, data["sampled_at_ms"] / 1000.0)
                if hit:
                    self.hurt_seen.append(hit)

    def decision_response(self, row: dict, ts: float) -> None:
        payload = self.requests.pop(row.get("request_id"), None)
        response = row.get("response") if isinstance(row.get("response"), dict) else {}
        answers = response.get("answers") if isinstance(response.get("answers"), dict) else {}
        if payload is None or not answers:
            return
        self.frames.append({"t": ts, "id": row.get("request_id"), "answers": answers,
                            "state": payload.get("state") or {}, "questions": payload.get("questions") or {}})


def chosen_option(frame: dict) -> tuple[str, str] | None:
    """(question, option) the Body acts on: the protection pick when the frame says danger, else the main question."""
    answers = frame["answers"]
    danger, protect, main = answers.get("d"), answers.get("p"), answers.get("q")
    if isinstance(protect, dict) and isinstance(danger, dict) and danger.get("choice") == "in_danger":
        return "p", protect.get("choice")
    if isinstance(main, dict) and main.get("choice"):
        return "q", main.get("choice")
    return None


def option_text(frame: dict, question: str, choice: str) -> str:
    criteria = (frame["questions"].get(question) or {}).get("criteria") or {}
    return str(criteria.get(choice) or "")


def mob_facts(threats: str) -> list[dict]:
    """The mobs of the frame's "What the Body sees" sentence list: name, distance, flags."""
    head = threats.split("What the Body sees:", 1)
    if len(head) < 2:
        return []
    mobs = []
    for match in MOB_ENTRY.finditer(head[1].strip()):
        body = match.group("body")
        dist = DIST_WORDS.search(body)
        if dist:
            mobs.append({"name": match.group("name").strip().lower().replace(" ", "_"), "dist": float(dist.group(1)),
                         "swelling": "swelling" in body, "unseen": "out of the Body's sight" in body})
    return mobs


def in_reach(mob: dict) -> bool:
    if mob["unseen"]:
        return False
    name, dist = mob["name"], mob["dist"]
    if name == "creeper":
        return dist <= CREEPER_SWELL_REACH or (mob["swelling"] and dist <= CREEPER_BLAST_REACH)
    if name in SHOOTERS:
        return dist <= SHOOTER_RANGE
    return dist <= MELEE_REACH


def names_harm(text: str, mob: str) -> bool:
    """Does an option's own text, without the Agent's quoted words and the switching note, name the mob or a harm?"""
    own = SWITCH_NOTE.sub("", QUOTED.sub("", text))
    return bool(HARM_WORDS.search(own)) or mob.replace("_", " ") in own.lower()


def stays_put(choice: str, text: str, frame_t: float, picks: list[dict]) -> bool:
    """Does the option leave the Body in its cell? The executed tool says so when known, else the option's words."""
    if choice in STAY_CHOICES:
        return True
    for pick in picks:
        if pick["choice"] == choice and 0.0 <= pick["t"] - frame_t <= 2.0:
            return pick["tool"] in STAY_TOOLS
    return choice.startswith("rule_") and bool(STAY_TEXT.search(text))


def on_goal_sample(sample: dict, goal: list[float]) -> bool:
    pos = sample["pos"]
    return (abs(pos[0] - goal[0]) <= ARRIVAL_ON_GOAL_XZ and abs(pos[2] - goal[2]) <= ARRIVAL_ON_GOAL_XZ
            and abs(pos[1] - goal[1]) <= ARRIVAL_ON_GOAL_Y)


def walk_reach(kind: str) -> float:
    if kind == "creeper":
        return WALK_REACH_CREEPER
    return WALK_REACH_SHOOTER if kind in SHOOTERS else WALK_REACH_MELEE


def nearest_of(sample: dict, kind: str):
    """(distance, hostile) of the nearest hostile of this kind in a sample's entity list, or None."""
    found = [(math.dist(sample["pos"], m["pos"]), m) for m in sample["hostiles"] or [] if m["type"] == kind]
    return min(found, key=lambda f: f[0]) if found else None


def walked_into(window: list[dict], kind: str, hit_at: float):
    """(earlier sample, hostile, last own sample) when the Body's own move ended in reach of the hostile that hit it."""
    reach = walk_reach(kind)
    seen = [(s, nearest_of(s, kind)) for s in window]
    seen = [(s, n) for s, n in seen if n]
    at_hit = [n for s, n in seen if s["t"] >= hit_at - WALK_NOW_S]
    own = [s for s in window if s["own"] and s["t"] >= hit_at - WALK_AFTER_S]
    if not at_hit or not own:
        return None
    mob, end = at_hit[-1][1], own[-1]
    if math.dist(end["pos"], mob["pos"]) > reach:
        return None
    for earlier, (far, _) in seen:
        if not earlier["own"] or end["t"] - earlier["t"] < WALK_MIN_SPAN_S or far <= reach + WALK_BEYOND_REACH:
            continue
        closer = math.dist(earlier["pos"], mob["pos"]) - math.dist(end["pos"], mob["pos"])
        if closer >= WALK_MIN_BLOCKS and math.dist(earlier["pos"], end["pos"]) >= WALK_MIN_BLOCKS:
            return earlier, mob, end
    return None


def fmt(pos) -> str:
    return "[" + ", ".join(f"{v:.1f}" for v in pos) + "]"


class Run:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        path = run_files.trace(run_dir)
        self.t0, self.t1 = idle.trace_bounds(path)
        self.scan = Scan()
        for row in idle.read_events(path, NAMES):
            self.scan.feed(row)
        self.scan.excluded += [(start, start + WINDOW_OPEN_MAX_S) for start in self.scan.opened.values()]
        self.scan.excluded.sort()
        self.scan.samples.sort(key=lambda s: s["t"])
        for sample in self.scan.samples:
            sample["own"] = sample["source"] == "action" and not self.in_excluded(sample["t"])
        self.times = [s["t"] for s in self.scan.samples]
        self.frame_times = [f["t"] for f in self.scan.frames]
        self.hits = self.merge_hits(failures.read_hurt_lines(run_files.client_log(path)))

    def in_excluded(self, t: float) -> bool:
        return any(start <= t <= end for start, end in self.scan.excluded)

    def rel(self, t: float) -> float:
        return round(t - self.t0, 1)

    def merge_hits(self, lines: list[dict]) -> list[dict]:
        hits = [{"t": h["t"], "damage": strip_ns(h.get("type")), "by": strip_ns(h.get("by")),
                 "dist": float(h["dist"]) if h.get("dist") not in (None, "") else None, "via": strip_ns(h.get("via")),
                 "src": "client_log"} for h in lines]
        unique = {}
        for hit in sorted(self.scan.hurt_seen, key=lambda h: h["ago"]):
            unique.setdefault((hit["key"], hit["damage"], round(hit["t"])), hit)
        for hit in sorted(unique.values(), key=lambda h: h["t"]):
            if not any(abs(hit["t"] - h["t"]) <= HIT_MERGE_S and hit["damage"] == h["damage"] for h in hits):
                hits.append(hit)
        hits.sort(key=lambda h: h["t"])
        for hit in hits:
            hit["class"] = failures.classify(hit["damage"], hit["by"], hit["via"])
        return [h for h in hits if self.cost_health(h)]

    def cost_health(self, hit: dict) -> bool:
        """A logged hit that the health samples around it do not show falling (a blocked arrow, a resisted cloud)
        is no hit."""
        around = [s["health"] for s in self.sample_range(hit["t"] - HIT_CONFIRM_S, hit["t"] + HIT_CONFIRM_S)]
        return len(around) < 2 or any(a - b > HIT_MIN_DROP for a, b in zip(around, around[1:]))

    def frame_before(self, t: float) -> int | None:
        index = bisect_left(self.frame_times, t) - 1
        if index >= 0 and t - self.frame_times[index] <= FRAME_LOOKBACK_S:
            return self.scan.frames[index]["id"]
        return None

    def sample_range(self, start: float, end: float) -> list[dict]:
        return self.scan.samples[bisect_left(self.times, start):bisect_left(self.times, end)]

    def event(self, kind: str, t: float, frame, a: str, b: str, **detail) -> dict:
        return {"run": self.run_dir.name, "kind": kind, "t_s": self.rel(t), "frame": frame, "a": a, "b": b,
                "detail": detail}

    def mob_hits(self) -> list[dict]:
        return [h for h in self.hits if h["class"].startswith("creature:") or h["class"] == "explosion"]

    def k1(self) -> list[dict]:
        out = []
        mobs = self.mob_hits()
        times = [h["t"] for h in mobs]
        for claim in self.scan.claims:
            if not claim["safe"]:
                continue
            for hit in mobs[bisect_left(times, claim["t"]):]:
                if hit["t"] > claim["t"] + CLAIM_WINDOW_S:
                    break
                where = f" at {hit['dist']:.1f} blocks" if hit["dist"] is not None else ""
                out.append(self.event(
                    "K1", claim["t"], self.frame_before(claim["t"]), f"{claim['tool']} {claim['reason']}",
                    f"{hit['class']} hit {hit['t'] - claim['t']:.1f} s later{where}",
                    damage=hit["damage"], by=hit["by"]))
                break
        return out

    def k2(self) -> list[dict]:
        out, done = [], []
        hazard = [h for h in self.hits if h["class"] in FOOTING_HAZARDS]
        for arrival in sorted(self.scan.arrivals, key=lambda a: a["t"]):
            goal = arrival["goal"]
            before = self.sample_range(arrival["t"] - ARRIVAL_LOOKBACK_S, arrival["t"] + 0.001)
            on_goal = [on_goal_sample(s, goal) for s in before]
            if True not in on_goal:
                continue
            last = len(on_goal) - 1 - on_goal[::-1].index(True)
            first = last
            while first > 0 and on_goal[first - 1]:
                first -= 1
            at, left = before[first]["t"], before[last]["t"]
            until = min(left, at + ARRIVAL_STAY_MAX_S) + ARRIVAL_WINDOW_S
            if any(abs(at - t) <= ARRIVAL_WINDOW_S and math.dist(goal, g) <= 1.5 for t, g in done):
                continue
            done.append((at, goal))
            hurt = [h for h in hazard if at + ARRIVAL_MIN_AFTER_S <= h["t"] <= until and self.near_goal(h["t"], goal)
                    and not any(p["class"] == h["class"] and at - ARRIVAL_PRIOR_HURT_S <= p["t"] < at for p in hazard)]
            if hurt:
                out.append(self.event(
                    "K2", at, self.frame_before(at), f"{arrival['what']} at {fmt(goal)}",
                    f"{hurt[0]['class']} damage {hurt[0]['t'] - at:.1f} s after arriving",
                    reported_at=self.rel(arrival["t"])))
        return out

    def near_goal(self, t: float, goal: list[float]) -> bool:
        """Is the Body, at the sample nearest in time, still within ARRIVAL_NEAR_XZ of the goal sideways?"""
        near = self.sample_range(t - 0.6, t + 0.6)
        if not near:
            return False
        sample = min(near, key=lambda s: abs(s["t"] - t))
        return math.dist((sample["pos"][0], sample["pos"][2]), (goal[0], goal[2])) <= ARRIVAL_NEAR_XZ

    def k3(self) -> list[dict]:
        out = []
        last: dict[str, dict] = {}
        for stall in sorted(self.scan.stalls, key=lambda s: s["t"]):
            item = stall["item"]
            finish = self.scan.finishes.get(stall["activity"])
            near = self.sample_range(stall["t"] - 5.0, stall["t"] + 5.0)
            pos = near[-1]["pos"] if near else None
            previous = last.get(item)
            stall["chain"] = self.rel(stall["t"])
            if (previous and stall["t"] - previous["t"] <= STALL_REOFFER_S and stall["case"] == previous["case"]
                    and finish and previous["finish"] and finish["inventory"] == previous["finish"]["inventory"]
                    and pos and previous["pos"] and math.dist(pos, previous["pos"]) <= STALL_SAME_PLACE):
                stall["chain"] = previous["chain"]
                out.append(self.event(
                    "K3", stall["t"], None,
                    f"item {item} stalled ({previous['case']}) at {self.rel(previous['t'])} s, Body unchanged",
                    f"item {item} offered again {stall['t'] - previous['t']:.1f} s later and stalled again "
                    f"({stall['case']})", chain_start=stall["chain"]))
            last[item] = {**stall, "finish": finish, "pos": pos}
        return out

    def k4(self) -> list[dict]:
        out = []
        times = [c["t"] for c in self.scan.claims]
        for frame in self.scan.frames:
            in_danger = ((frame["answers"].get("d") or {}).get("probabilities") or {}).get("in_danger")
            if not isinstance(in_danger, (int, float)):
                continue
            for claim in self.scan.claims[bisect_left(times, frame["t"] - SAME_SECOND_S):]:
                if claim["t"] > frame["t"] + SAME_SECOND_S:
                    break
                if (in_danger >= DANGER_P and claim["safe"]) or (in_danger <= 1 - DANGER_P and not claim["safe"]):
                    if out and out[-1]["frame"] == frame["id"] and out[-1]["detail"]["body_says_safe"] == claim["safe"]:
                        break
                    out.append(self.event(
                        "K4", frame["t"], frame["id"], f"Decision d: in_danger {in_danger:.2f}",
                        f"{claim['tool']} {claim['reason']} {claim['t'] - frame['t']:+.1f} s",
                        body_says_safe=claim["safe"]))
        return out

    def k5(self) -> list[dict]:
        out = []
        for frame in self.scan.frames:
            picked = chosen_option(frame)
            if not picked or not picked[1]:
                continue
            question, choice = picked
            text = option_text(frame, question, choice)
            if not stays_put(choice, text, frame["t"], self.scan.picks):
                continue
            mobs = [m for m in mob_facts(str(frame["state"].get("threats") or "")) if in_reach(m)]
            unnamed = [m for m in mobs if not names_harm(text, m["name"])]
            if unnamed:
                worst = min(unnamed, key=lambda m: m["dist"])
                out.append(self.event(
                    "K5", frame["t"], frame["id"], f"chose {choice}: {QUOTED.sub('', text)[:160].strip()}",
                    f"frame facts: {worst['name']} {worst['dist']:g} blocks" + (" swelling" if worst["swelling"] else ""),
                    option=choice, mobs=[f"{m['name']} {m['dist']:g}" for m in unnamed]))
        return out

    def k6(self) -> list[dict]:
        out, last_hit = [], {}
        for hit in self.mob_hits():
            kind = hit["by"]
            if not kind or hit["t"] - last_hit.get(kind, -1e9) <= WALK_HIT_DEDUPE_S:
                continue
            found = walked_into(self.sample_range(hit["t"] - WALK_LOOKBACK_S, hit["t"] + 0.5), kind, hit["t"])
            if found:
                last_hit[kind] = hit["t"]
                seen, mob, now = found
                out.append(self.event(
                    "K6", hit["t"], self.frame_before(hit["t"]),
                    f"{kind} seen {math.dist(seen['pos'], mob['pos']):.1f} blocks away at {self.rel(seen['t'])} s "
                    f"(Body at {fmt(seen['pos'])})",
                    f"Body walked to {fmt(now['pos'])}, {math.dist(now['pos'], mob['pos']):.1f} blocks from where the {kind} "
                    f"was at the hit; hit ({hit['class']}) {hit['t'] - now['t']:.1f} s after the walk's last sample", by=kind,
                    moved=round(math.dist(now["pos"], seen["pos"]), 1)))
        return out

    def contradictions(self) -> list[dict]:
        found = [*self.k1(), *self.k2(), *self.k3(), *self.k4(), *self.k5(), *self.k6()]
        return sorted(found, key=lambda e: (e["t_s"], e["kind"]))

    def hours(self) -> float:
        return max(self.t1 - self.t0, 1.0) / 3600.0


def collect(run_dir: Path) -> tuple[list[dict], float]:
    run = Run(run_dir)
    return run.contradictions(), run.hours()


def episodes(events: list[dict]) -> int:
    """Events of one kind that follow each other within EPISODE_GAP_S count as one episode."""
    count, last = 0, {}
    for event in sorted(events, key=lambda e: e["t_s"]):
        if event["t_s"] - last.get(event["kind"], -1e9) > EPISODE_GAP_S:
            count += 1
        last[event["kind"]] = event["t_s"]
    return count


def format_table(per_run: list[tuple[str, list[dict], float]]) -> str:
    head = f"{'run':14s} {'hours':>6s} " + " ".join(f"{k:>5s}" for k in KINDS) + f" {'total':>6s} {'per_h':>7s} {'eps':>5s} {'eps_h':>6s}"
    lines = [head]
    totals, hours, eps = Counter(), 0.0, 0
    for name, events, run_hours in per_run:
        counts = Counter(e["kind"] for e in events)
        totals.update(counts)
        hours += run_hours
        lines.append(f"{name:14s} {run_hours:6.2f} " + " ".join(f"{counts[k]:5d}" for k in KINDS)
                     + f" {len(events):6d} {len(events) / run_hours:7.1f} {episodes(events):5d} {episodes(events) / run_hours:6.1f}")
        eps += episodes(events)
    lines.append(f"{'all':14s} {hours:6.2f} " + " ".join(f"{totals[k]:5d}" for k in KINDS)
                 + f" {sum(totals.values()):6d} {sum(totals.values()) / max(hours, 1e-9):7.1f} {eps:5d} {eps / max(hours, 1e-9):6.1f}")
    lines.append(f"{'per hour':14s} {'':6s} " + " ".join(f"{totals[k] / max(hours, 1e-9):5.1f}" for k in KINDS))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--jsonl-only", action="store_true")
    parser.add_argument("--table-only", action="store_true")
    args = parser.parse_args(argv)
    per_run = []
    for run_dir in args.runs:
        try:
            events, run_hours = collect(run_dir)
        except FileNotFoundError as error:
            print(f"skipped: {error}", file=sys.stderr)
            continue
        per_run.append((run_dir.name, events, run_hours))
    if not args.table_only:
        for _, events, _ in per_run:
            for event in events:
                print(json.dumps(event, ensure_ascii=False))
    if not args.jsonl_only:
        if not args.table_only:
            print()
        print(format_table(per_run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
