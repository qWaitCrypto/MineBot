"""When a whole-situation review is due, what its fact ledger says, and how its prompt opens.

Pure logic: no I/O and no clock. The caller passes the time, so the live session
and the offline replay (tools/levers/review_replay.py) run this same code on the
same trace-shaped events.

A review comes due by a stall (the same project rewritten again and again, the
same program result over and over, no progress for an hour), by the floor (an
hour without one) or by a waiting moment alone. It is handed over at a waiting
moment (a program waiting on the world, the sleep window, the Agent itself
waiting) when one comes; a stall or the floor that finds none within
STALL_HOLD_S is handed over anyway.
"""
from __future__ import annotations

from collections import Counter, deque
from collections.abc import Mapping
import json
import math
import re

RATE_S = 1800.0          # at most one review per 30 minutes; the run's start counts as the last one
FLOOR_S = 3600.0         # at least one per hour
STALL_HOLD_S = 600.0     # a stall waits this long for a waiting moment, then is handed over anyway
STALL_WINDOW_S = 1200.0  # stall signals look back 20 minutes
PROGRESS_WINDOW_S = 3600.0
WAIT_OPEN_S = 20.0
LEDGER_LIMIT = 6000
SELF_CANCELLED = ("replaced", "cancelled")
FINISHED = ("retired", "removed", "done")

PROMPT = (
    "1. What has advanced my goal since the last review? What is the next milestone?\n"
    "2. Which steps worked, which failed, and which did I stop myself? What evidence changed?\n"
    "3. What can I accomplish now with what I have? Which missing supply actually blocks that step?\n"
    "4. Compare the likely gain and possible loss of proceeding with the cost of waiting, "
    "returning or preparing more. What would the extra time buy?\n"
    "5. Which plan still serves the goal? What would justify changing it?\n"
    "Keeping my current plan is a fine conclusion; I do not switch for the sake of switching. Whatever I decide, "
    "I write it into my projects or notes so it outlasts this moment.\n"
)

_MOMENT = {
    "program_wait": "my program is waiting on the world",
    "sleep_window": "it is time to sleep",
    "agent_wait": "I have ended my turn and am waiting",
}


def result_kind(event: Mapping) -> str:
    """One program's end in a few words: completed, replaced, cancelled, error:<type>, or its reason."""
    if event.get("goal_result") == "ran_unproven" or event.get("outcome") == "ran_unproven":
        return "ran_unproven"
    if event.get("goal_result") == "completed" or event.get("outcome") == "completed":
        return "completed"
    # A replacement's goal_reason can be the Agent's own prose, not a tool failure.
    if event.get("goal_result") == "replaced" or str(event.get("end_reason") or "").startswith("replaced by "):
        return "replaced"
    reason = next((str(event[key]) for key in ("goal_reason", "end_reason", "outcome", "goal_result",
                                                 "execution_result", "status") if event.get(key)), "unknown")
    if reason in ("completed", "success", "goal_completed"):
        return "completed"
    if reason.startswith("replaced"):
        return "replaced"
    if reason.startswith(("cancel", "stopped by")):
        return "cancelled"
    error = re.match(r"([A-Za-z_][\w.]*(?:Error|Exception))\b", reason)
    if error:
        return "error:" + error.group(1)
    return reason[:60]


def review_prompt(detail: Mapping | None, ledger: Mapping) -> str:
    """The review message: an opening that says what brought it, the fixed questions, the ledger."""
    detail = detail or {}
    parts = [text for text in (_MOMENT.get(str(detail.get("moment") or "")), cause_text(detail)) if text]
    opening = "; ".join(parts) or "it is time"
    return ("REVIEW. " + opening[0].upper() + opening[1:] + ", so I step back and look at my whole situation "
            "before going on.\n" + PROMPT
            + "FACTS: " + json.dumps(ledger, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def cause_text(detail: Mapping) -> str | None:
    cause = detail.get("cause")
    if cause == "project_rewritten":
        return f"I have rewritten {detail.get('project')} {detail.get('writes')} times in 20 minutes"
    if cause == "repeated_result":
        what = f" for {detail['project']}" if detail.get("project") else ""
        return f"my last 3 programs{what} ended {detail.get('result')}"
    if cause == "no_progress":
        return (f"no new kind of item for {detail.get('minutes')} minutes, and health and food are no higher "
                "than an hour ago")
    if cause == "floor":
        return f"{detail.get('minutes')} minutes have passed since I last stepped back"
    return None


def _distance(a, b) -> int | None:
    try:
        return round(math.dist([float(v) for v in a][:3], [float(v) for v in b][:3]))
    except (TypeError, ValueError):
        return None


def places_of(view: Mapping, entries: list | None = None) -> dict:
    """What the view and the world record already know, with distances: furnaces, own beds, portals,
    remembered places, containers with what they held at the Body's last look, and crops in sight.
    Nothing is written for what has no record."""
    here = view.get("position") or view.get("pos")
    if isinstance(here, Mapping):
        here = [here.get("x"), here.get("y"), here.get("z")]
    out: dict = {}
    furnaces = [{"pos": f.get("pos"), "distance": f.get("distance"), "slots": f.get("slots")}
                for f in view.get("known_furnaces") or () if isinstance(f, Mapping)]
    if furnaces:
        out["furnaces"] = furnaces[:6]
    beds = [{"pos": b.get("pos"), "dimension": b.get("dimension"), "distance": _distance(b.get("pos"), here)}
            for b in view.get("own_beds") or () if isinstance(b, Mapping)]
    if beds:
        out["beds"] = beds[:4]
    portals = [{"pos": p.get("pos"), "dimension": p.get("dimension"), "distance": _distance(p.get("pos"), here)}
               for p in view.get("known_portals") or () if isinstance(p, Mapping)]
    if portals:
        out["portals"] = portals[:6]
    remembered = [{key: r[key] for key in ("kind", "name", "block", "pos", "dimension") if r.get(key) is not None}
                  | {"distance": _distance(r.get("pos"), here)}
                  for r in view.get("remembered") or () if isinstance(r, Mapping) and r.get("kind") != "bed"]
    if remembered:
        out["named_and_remembered"] = remembered[:12]
    dimension = view.get("dimension")
    containers = sorted(
        ({"pos": e.get("pos"), "block": e.get("block"), "distance": _distance(e.get("pos"), here),
          "items": dict(sorted(e["items"].items(), key=lambda kv: -kv[1])[:10]),
          "complete": e.get("complete")}
         for e in entries or () if isinstance(e, Mapping) and isinstance(e.get("items"), Mapping)
         and e.get("kind") in ("container", "chest", "storage") and not e.get("gone")
         and (not dimension or not e.get("dimension") or e.get("dimension") == dimension)),
        key=lambda row: (row["distance"] is None, row["distance"] or 0))
    if containers:
        out["containers"] = containers[:6]
    crops = view.get("crops")
    if isinstance(crops, Mapping) and crops:
        out["crops_in_sight"] = {str(kind): {"planted": c.get("planted"), "ripe": c.get("ripe")}
                                 for kind, c in crops.items() if isinstance(c, Mapping)}
        if view.get("bare_farmland") is not None:
            out["crops_in_sight"]["bare_farmland"] = view.get("bare_farmland")
    return out


class ReviewHistory:
    """Trace-derived state shared by runtime scheduling and offline replay.

    project_writes_from_tool_calls is for traces older than the
    life_project_written event: their project writes are read from the
    update_life_project tool calls, rejected ones included.
    """

    def __init__(self, *, project_writes_from_tool_calls: bool = False) -> None:
        self.tool_call_writes = project_writes_from_tool_calls
        self.started_at: float | None = None
        self.last_review_started: float | None = None
        self.last_review_conclusion: str = ""
        self.states: deque[dict] = deque(maxlen=3000)
        self.item_first_seen: dict[str, float] = {}
        self.waits: dict[str, float] = {}
        self.projects: dict[str, list[dict]] = {}
        self.project_status: dict[str, str] = {}
        # [ts, kind, project, record]; one row per program, whichever of its end events came first
        self.program_results: deque[list] = deque(maxlen=200)
        self._result_by_record: dict[str, list] = {}
        self.tool_changes: list[dict] = []
        self.memory_writes = 0
        self.program_starts = 0
        self.protection = 0
        self.encounters = 0
        self.held_since: float | None = None
        self.due_detail: dict = {}

    # -- events -----------------------------------------------------------------------------------------

    def observe(self, event: Mapping) -> None:
        name = event.get("event")
        ts = event.get("ts")
        if not isinstance(ts, (int, float)):
            return
        now = float(ts)
        if self.started_at is None:
            self.started_at = now
        if name == "body_state":
            row = dict(event)
            self.states.append(row)
            inv = row.get("inventory_counts")
            if isinstance(inv, Mapping):
                for item, count in inv.items():
                    if count and str(item) not in self.item_first_seen:
                        self.item_first_seen[str(item)] = now
        elif name == "body_program_wait":
            wait_id = str(event.get("wait_id") or "")
            if wait_id:
                if event.get("phase") == "registered":
                    self.waits[wait_id] = now
                elif event.get("phase") == "ended":
                    self.waits.pop(wait_id, None)
        elif name in {"body_program_finished", "life_project_finished"}:
            self._program_ended(now, event)
        elif name == "body_program_started":
            self.program_starts += 1
        elif name == "life_project_written":
            self._project_written(now, str(event.get("project") or "unknown"), str(event.get("operation") or "unknown"),
                                  event.get("status"))
        elif name == "model_tool_call":
            tool = str(event.get("tool") or "")
            if tool == "update_life_project" and self.tool_call_writes:
                args = str(event.get("arguments_summary") or event.get("arguments") or "")
                operation = self._extract(args, "operation") or "unknown"
                self._project_written(now, self._extract(args, "id") or "unknown", operation,
                                      self._extract(args, "status"))
            elif tool in {"write_memory", "update_memory", "create_memory", "append_memory", "write_note"}:
                self.memory_writes += 1
        elif name == "review_started":
            self.last_review_started = now
        elif name == "review_finished":
            self.last_review_conclusion = str(event.get("conclusion") or "")[:600]
        elif name == "protection_episode":
            self.protection = max(0, self.protection + (1 if event.get("phase") == "begin" else -1))
        elif name == "encounter_started":
            self.encounters += 1
        elif name == "encounter_ended":
            self.encounters = max(0, self.encounters - 1)

    def _program_ended(self, now: float, event: Mapping) -> None:
        # A ladder program ends with life_project_finished (it names the project) and body_program_finished
        # (it does not); both carry the same work record: one program, one row.
        record = str(event.get("work_record_id") or event.get("record_id") or event.get("program_id") or "")
        project = event.get("project")
        project = str(project) if project not in (None, "", "None") else ""
        row = self._result_by_record.get(record) if record else None
        if row is not None:
            if project and not row[2]:
                row[2] = project
            return
        row = [now, result_kind(event), project, record]
        if len(self.program_results) == self.program_results.maxlen:
            dropped = self.program_results[0]
            self._result_by_record.pop(dropped[3], None)
        self.program_results.append(row)
        if record:
            self._result_by_record[record] = row

    def _project_written(self, now: float, pid: str, operation: str, status: object) -> None:
        row = {"ts": now, "id": pid, "operation": operation}
        self.projects.setdefault(pid, []).append(row)
        self.tool_changes.append({"kind": "project", **row})
        if operation in ("remove", "retire"):
            self.project_status[pid] = "removed" if operation == "remove" else "retired"
        elif isinstance(status, str) and status:
            self.project_status[pid] = status
        elif pid not in self.project_status or self.project_status[pid] in FINISHED:
            self.project_status[pid] = "active"

    @staticmethod
    def _extract(text: str, key: str) -> str | None:
        match = re.search(r'"' + re.escape(key) + r'"\s*:\s*"([^"]+)', text)
        return match.group(1) if match else None

    # -- when -------------------------------------------------------------------------------------------

    def _stall(self, now: float) -> dict | None:
        busiest = max(((pid, sum(1 for row in rows if now - row["ts"] <= STALL_WINDOW_S))
                       for pid, rows in self.projects.items()), key=lambda pair: pair[1], default=None)
        if busiest is not None and busiest[1] >= 3:
            return {"cause": "project_rewritten", "project": busiest[0], "writes": busiest[1]}
        # The Agent's own replacing is the rewriting above, not a result of the work.
        recent = [row for row in self.program_results
                  if now - row[0] <= STALL_WINDOW_S and row[1] not in SELF_CANCELLED]
        last = recent[-3:]
        if (len(last) == 3 and last[-1][1] not in ("completed", "ran_unproven")
                and len({(row[1], row[2]) for row in last}) == 1):
            return {"cause": "repeated_result", "result": last[-1][1], "project": last[-1][2] or None}
        if self.item_first_seen and self.states:
            since_new = now - max(self.item_first_seen.values())
            old = next((s for s in reversed(self.states) if now - float(s.get("ts", now)) >= PROGRESS_WINDOW_S), None)
            current = self.states[-1]
            if since_new >= PROGRESS_WINDOW_S and isinstance(old, Mapping):
                values = (current.get("health"), old.get("health"), current.get("food"), old.get("food"))
                if all(isinstance(x, (int, float)) for x in values) and values[0] <= values[1] and values[2] <= values[3]:
                    return {"cause": "no_progress", "minutes": round(since_new / 60)}
        return None

    def due(self, now_s: float, *, sleep_window_open: bool, agent_waiting: bool) -> str | None:
        """The trigger name when a review should be handed over now, else None; due_detail says more."""
        now = float(now_s)
        if self.started_at is None:
            return None
        last = self.last_review_started if self.last_review_started is not None else self.started_at
        if now - last < RATE_S or self.protection or self.encounters:
            return None
        cause = self._stall(now)
        if cause is None and now - last >= FLOOR_S:
            cause = {"cause": "floor", "minutes": round((now - last) / 60)}
        moment = None
        if any(now - started >= WAIT_OPEN_S for started in self.waits.values()):
            moment = "program_wait"
        elif sleep_window_open:
            moment = "sleep_window"
        elif agent_waiting:
            moment = "agent_wait"
        if cause is None:
            self.held_since = None
        elif self.held_since is None:
            self.held_since = now
        if moment is None and (cause is None or now - self.held_since < STALL_HOLD_S):
            return None
        self.due_detail = {**(cause or {}), "moment": moment}
        return (cause or {}).get("cause") or moment

    def mark_review_started(self, now_s: float) -> None:
        self.last_review_started = float(now_s)
        self.held_since = None

    # -- what ---------------------------------------------------------------------------------------------

    def ledger(self, now_s: float, *, view: Mapping, projects: list | None, places: Mapping) -> dict:
        """Facts only, at most LEDGER_LIMIT characters; what does not fit is cut and named."""
        from minebot.body.food import EDIBLE
        from minebot.body.furnace import FUEL_BURN_SECONDS

        now = float(now_s)
        current = dict(view) if isinstance(view, Mapping) else {}
        old = next((s for s in reversed(self.states) if now - float(s.get("ts", now)) >= PROGRESS_WINDOW_S), {})
        inv = current.get("inventory_counts") or current.get("inventory") or {}
        inv = {str(k).removeprefix("minecraft:"): v for k, v in inv.items()
               if isinstance(v, (int, float)) and v} if isinstance(inv, Mapping) else {}
        gear_words = ("sword", "pickaxe", "_axe", "shovel", "hoe", "bow", "shield", "helmet", "chestplate",
                      "leggings", "boots", "bucket", "flint_and_steel", "shears", "fishing_rod")
        gear = {k: v for k, v in inv.items() if any(w in k for w in gear_words)}
        food = {k: v for k, v in inv.items() if k in EDIBLE}
        fuel = {k: v for k, v in inv.items() if k in FUEL_BURN_SECONDS and k not in gear}
        other = dict(sorted(((k, v) for k, v in inv.items() if k not in food and k not in fuel and k not in gear),
                            key=lambda x: -x[1])[:8])
        wear = current.get("tool_wear")
        worn = current.get("armor")
        outcomes: Counter = Counter()
        cancelled: Counter = Counter()
        for ts, kind, _project, _record in self.program_results:
            if now - ts <= PROGRESS_WINDOW_S:
                (cancelled if kind in SELF_CANCELLED else outcomes)[kind] += 1
        rows = []
        given = list(projects) if projects else [{"id": pid, "status": status} for pid, status in self.project_status.items()]
        for p in given:
            pid = str((p.get("id") if isinstance(p, Mapping) else getattr(p, "id", p)) or "")
            status = (p.get("status") if isinstance(p, Mapping) else getattr(p, "status", None)) or self.project_status.get(pid)
            if status in FINISHED:
                continue
            changes = self.projects.get(pid, [])
            rows.append({"id": pid, "status": status or "active",
                         "minutes_since_written": None if not changes else round((now - changes[-1]["ts"]) / 60, 1),
                         "writes_last_60m": sum(now - x["ts"] <= PROGRESS_WINDOW_S for x in changes),
                         "last_program_result": next((r[1] for r in reversed(self.program_results) if r[2] == pid), None)})
        used = current.get("inventory_slots_used", current.get("slots_used"))
        ledger = {
            "health": current.get("health"), "food": current.get("food"),
            "health_60_min_ago": old.get("health"), "food_60_min_ago": old.get("food"),
            "dimension": current.get("dimension"),
            "equipment_and_tools": gear,
            "inventory": {"slots_used": used, "slots_total": 36 if used is not None else None,
                          "food": food, "fuel": fuel, "other_top": other},
            "projects": rows,
            "minutes_since_new_item_kind": None if not self.item_first_seen
            else round((now - max(self.item_first_seen.values())) / 60, 1),
            "program_results_last_60m": dict(outcomes),
            "self_cancelled_last_60m": dict(cancelled),
            "known_places": dict(places or {}),
            "last_review_conclusion": self.last_review_conclusion[:600],
        }
        if isinstance(worn, Mapping):
            ledger["worn"] = {str(k): v for k, v in worn.items() if v}
        if isinstance(wear, list) and wear:
            ledger["uses_left"] = {str(e.get("item")): f"{e.get('left')}/{e.get('max')}" for e in
                                   sorted((e for e in wear if isinstance(e, Mapping)),
                                          key=lambda e: (e.get("left") or 0) / max(1, e.get("max") or 1))[:10]}
        cut = []
        for key, smaller in (("last_review_conclusion", lambda v: v[:200]),
                             ("known_places", lambda v: {k: (x[:3] if isinstance(x, list) else x) for k, x in v.items()}),
                             ("projects", lambda v: v[:10]),
                             ("known_places", lambda v: "cut"),
                             ("projects", lambda v: v[:5])):
            if len(json.dumps(ledger, ensure_ascii=False, separators=(",", ":"))) <= LEDGER_LIMIT - 80:
                break
            ledger[key] = smaller(ledger[key])
            cut.append(key)
        if cut:
            ledger["cut_to_fit"] = sorted(set(cut))
        return ledger

    def changes_since(self, start_index: int, *, memory_start: int = 0, programs_start: int = 0) -> str:
        parts = [f"{x['id']}:{x['operation']}" for x in self.tool_changes[start_index:]]
        memory_delta = max(0, self.memory_writes - memory_start)
        program_delta = max(0, self.program_starts - programs_start)
        if memory_delta:
            parts.append(f"memory:{memory_delta}")
        if program_delta:
            parts.append(f"programs:{program_delta}")
        return ", ".join(parts) or "none"
