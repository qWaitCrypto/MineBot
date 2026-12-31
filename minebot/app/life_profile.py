"""The Agent's own life profile: one JSON file per world and bot.

The Agent writes and revises it (``read_life`` / ``update_life`` /
``update_life_project``); the reflex loop reads it every idle frame.  The
program checks only shape and the write boundary of projects, never whether
the content is right.
"""
from __future__ import annotations

import copy
import difflib
import json
import math
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from minebot.app import guards
from minebot.app import posture as posture_module
from minebot.app.skill_format import MAX_SKILL_NAME_CHARS, SKILL_NAME_PATTERN
from minebot.app.file_writer import FileWriter
from minebot.app.wake_channel import EventLog
from minebot.app.world_record import WorldRecord, block_name, block_pos, dimension_id, place_id
from minebot.contract.item_names import game_item_name, is_item, near_items

# A profile written before places were kept in the world record held its home and outposts here; read, they
# move to the record's marks (legacy_site_places).
LEGACY_SITE_FIELDS = ("home", "outposts")
# Written with update_life, kept as marks on their places in the world record (world_record.mark_places).
PLACES_FIELD = "places"
PROFILE_FIELDS = (PLACES_FIELD, "mine", "belongings", "routine", "rules", "relationships", "personality",
                  "stance", "posture")
# Written with update_life beside the stance, kept on it: the stance's end
# condition in the checked form (guards.py).
STANCE_WHERE = "stance_where"
# Said once, in the where field of update_life_project: the checked form of a
# condition (guards.py), for ladder items and for the conditions of their work.
WHERE_HINT = (
    "Optional: the same condition as when, written so the program can check it on the Body's facts. One "
    "predicate per object: {\"daylight\": \"day\", \"dusk\" or \"night\", or a list of them} (the Overworld clock; in the "
    "Nether and the End there is no day or night, so it does not hold there); {\"dimension\": \"overworld\", "
    "\"nether\" or \"end\", or a list of them}; {\"open_sky\": true or false} (the sky straight above the Body); "
    "{\"item\": an item id, or "
    "logs, planks, wool, cooked_meat, raw_meat, food (what only fills hunger), bed, blocks (whole blocks to build with) or "
    "buckets (filled or empty), "
    "\"at_least\": n, \"at_most\": n} "
    "(neither means at least 1); "
    "{\"tool\": \"pickaxe\", \"axe\", \"shovel\", \"hoe\" or \"sword\", \"tier\": \"wooden\", \"stone\", \"iron\", \"diamond\" "
    "or \"netherite\"} (that tier or better, in the inventory or the main hand); {\"wears\": an item id, or head, "
    "chest, legs or feet}; {\"health\": {\"at_least\": n, \"at_most\": n}}; {\"hunger\": {\"at_least\": n, \"at_most\": "
    "n}}; {\"y\": {\"at_least\": n, \"at_most\": n}} (x, y or z of the feet block, signed. Combine axes with all. Equal bounds mean exact); {\"animals\": a kind, a list of kinds or \"any\", \"at_least\": n, \"at_most\": n, \"within\": blocks}; "
    "{\"hostiles\": the same as animals}; {\"near_block\": \"furnace\", \"blast_furnace\", \"smoker\", \"bed\", a "
    "list of them or \"any\" (any furnace), \"within\": blocks} (a furnace the Body smelted at or looked into, or "
    "a bed it placed, from its own record; with none known it has no fact); {\"fuel_for\": an item id or raw_meat, "
    "\"at_least\": n} (one kind of fuel carried can smelt n of it, every one carried without at_least); "
    "{\"text\": words} for a part no predicate says; and {\"all\": [...]}, "
    "{\"any\": [...]}, {\"not\": {...}}. For when 'it is daytime and a stone_pickaxe or better is in the "
    "inventory': {\"all\": [{\"daylight\": \"day\"}, {\"tool\": \"pickaxe\", \"tier\": \"stone\"}]}. While it does not "
    "hold, the item is not offered; when it holds, the item is offered with its condition said as checked; when "
    "a part has no fact (a {\"text\"} part, nothing sampled), the reflex layer judges when as before. When you write "
    "your profile while the item runs and its where then fails, its work stops and the item is put down for now; "
    "after protection takes the Body, it goes back to the item only while its where holds. The receipt names "
    "any part the program cannot read; the write is kept. Writing when without where drops the old where; {} removes it.")
# Said once, in the where field of a rule (update_life and update_life_project).
RULE_WHERE_HINT = (
    "Optional: the condition under which this rule may start, in the where form of update_life_project's items, "
    "checked on the Body's facts: while it does not hold, the rule is not offered; when a part has no fact, "
    "your when decides. when stays your words, said to the chooser. A where the program cannot read is refused. "
    "Work the rule started is checked against the where you write while it runs, and stops if it fails then.")
# Agent-confirmed stand cells at home; the anchor ``pos`` stays.
MAX_HOME_ARRIVALS = 4
PROJECT_STATUSES = ("active", "paused", "done")
MAX_TEXT_CHARS = 1000
# The Agent's reading of the Body's situation, read first in every frame:
# a few sentences, not a plan.
MAX_STANCE_CHARS = MAX_TEXT_CHARS
MAX_RELATIONSHIPS = 20
MAX_AREAS = 16
MAX_CONTAINERS = 32
# Home and outposts as old profiles held them.
MAX_OUTPOSTS = 8
MAX_HOLDS = 32
# The Agent's places (update_life places): how many one write gives, how many the record keeps, a name and a note.
MAX_PLACES_WRITTEN = 32
MAX_AGENT_PLACES = 128
MAX_PLACE_NAME_CHARS = 64
MAX_PLACE_NOTE_CHARS = MAX_TEXT_CHARS
PLACE_ROLES = ("home", "camp")
_PLACE_ID = re.compile(r"(overworld|the_nether|the_end)@(-?\d+),(-?\d+),(-?\d+)")
# What players said is theirs or shared.
MAX_BELONGINGS = 32
_ITEM_PATTERN = re.compile(r"[a-z0-9_.*-]{1,64}")
_DIMENSION_ID = re.compile(r"[a-z0-9_.-]+:[a-z0-9_./-]+")
# The projects are the Agent's plan ladder.
MAX_PROJECTS = 32
# An item's intent and when are one sentence each: the reflex layer reads
# them in every frame.  why and note are the Agent's own and keep
# MAX_TEXT_CHARS.
MAX_INTENT_CHARS = 300
_SENTENCE_HINT = ("intent and when are one sentence each, read by the reflex layer in every frame. Why, and what "
                  "to watch for, go in why or note; how each run went is kept in the item's account (LADDER, "
                  "read_life); a standing reaction is a rule (update_life); what you learned goes in write_memory.")
_NOTE_HINT = ("why and note are yours alone. How each run went is kept in the item's account (LADDER, read_life); "
              "what you learned goes in write_memory.")
MAX_RULES = 12
MAX_PROFILE_CHARS = 160_000
KEPT_CHANGES = 20
# Results kept in memory per project, and the run events since the last one;
# the run state is read from them.
KEPT_PROJECT_ROWS = 5
KEPT_PROJECT_EVENTS = 20
# Run states of a ladder item (a need), written by the program, never by the
# Agent: offerable; running; stalled (its next step
# would only repeat one that changed nothing on unchanged facts, or none of its
# parts fits); completed; failed (its time ran out, the Body could not do it,
# it was handed back); put_down (Decision put it down for now). A stalled or
# failed item, the Agent's or the Body's, is offerable again once what its
# rules read changes; a put-down item from the next frame on: a stall, a block
# or a hand-back is a fact on the need, not a lock.
# stopped_by_agent: the Agent itself ended the run (cancelled it, took the
# Body); it waits until the Agent changes it. ran_once: a one-shot item
# (one_shot) whose run has ended, however it ended; it is not offered again
# and leaves the ladder with the next write.
PROJECT_RUN_STATES = ("offerable", "running", "stalled", "completed", "failed", "put_down",
                      "stopped_by_agent", "ran_once", "invalid_program")
# The states of an item whose last run ended without completing.
ENDED_STATES = ("stalled", "failed", "put_down", "stopped_by_agent")
# The numbers of the Body's facts a need's measure may count, beside items.
MEASURED_FACTS = ("health", "food", "oxygen", "y")
# The cells a measure's box may hold: what one read_area answers.
MEASURE_BOX_MAX_CELLS = 512
# The tries kept on each need, newest last: the way, how it ended, as a fact.
KEPT_TRIES = 3
# The Agent's own needs open at once: its active items and
# the plans it delegated, not counting the Body's own and the items made from one call.
MAX_OPEN_NEEDS = 12
# Events one read_life slice shows when the Agent gives no limit.
NEED_EVENTS_SHOWN = 50
# Finished items read_life lists, newest first.
SHOWN_FINISHED = 20
_PROJECT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_GENERATED_ID = re.compile(r"work-(\d+)")
# Skills mounted on ladder items: the union
# over the items on the ladder, never more than this many or this much text.
# The Agent names Skills on its items. Templates also name their sources.
# The character limit bounds context, the count keeps the list readable.
MAX_MOUNTED_SKILLS = 8
MAX_MOUNTED_SKILL_CHARS = 64_000
_SKILLS_HINT = ("skills: names from AVAILABLE_SKILLS; each one's full text is added to your conversation once "
                "and stays in effect while the item is on the ladder; [] removes them.")
# The intent and when of a ladder item, as their schema fields say them.
_INTENT_HINT = ("One sentence in English on what the item is for. Decision reads it. Keep private reasoning "
                "in why or note and lasting observations in write_memory.")
_WHEN_HINT = ("In one English sentence tell Decision when this method fits and what would end it, "
              "even if the larger goal remains open. Use observable facts. Keep private detail in why or note, "
              "and lasting observations in write_memory.")


class LifeProfileError(ValueError):
    """The submitted profile or project does not have the required shape."""


# Author of the change that puts one of the Agent's own calls or delegated
# plans on the ladder; such changes never make the Agent's next write stale.
WORK_AUTHOR = "agent_work"
# Skill floor items the Body puts at the bottom of the ladder when it runs dry
# (see ladder_floor.py): like a work item, they change
# nothing the Agent read, so its next write is not stale.
FLOOR_AUTHOR = "skill_floor"
# The owner the Body writes on the items it puts on itself (Skill defaults,
# the walk back for the drops); every other item is the Agent's own.
BODY_OWNER = "body"


def work_role(project: Mapping[str, Any]) -> str:
    """The role an item's run holds the Body as (body_control.ADMISSION): the Agent's own item is the Agent's
    work and takes the Body from the Body's floor work, which waits for it."""
    return "body_work" if body_item(project) else "agent_work"


def body_item(project: Mapping[str, Any]) -> bool:
    """Whether the Body put this item on: its defaults come back by the Body's
    facts. Every other item is the Agent's own, in the Agent's queue: Decision
    is offered the first of them that can start, and one whose run stalled,
    was blocked or was handed back waits for the Agent."""
    return project.get("owner") == BODY_OWNER


class LifeRevisionConflict(LifeProfileError):
    """The profile changed since the writer read it."""


class LadderFull(LifeProfileError):
    """No item can leave to make room for another one."""


class SkillMountError(LifeProfileError):
    """A ladder item's skills cannot be mounted; ``code`` is the tool's reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class LifeProfileUnreadable(RuntimeError):
    """The profile file exists but cannot be read; it is never taken as empty."""


def load_profile(path: str | None = None) -> dict[str, Any]:
    raw = path or os.environ.get("MINEBOT_LIFE_PROFILE")
    if not raw:
        return {}
    try:
        value = json.loads(Path(raw).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def life_intent(profile: Mapping[str, Any]) -> str:
    parts = []
    for key in ("routine", "personality"):
        if isinstance(profile.get(key), str) and profile[key].strip():
            parts.append(profile[key].strip())
    relationships = profile.get("relationships")
    if isinstance(relationships, list):
        parts.extend(str(item.get("note")) for item in relationships
                     if isinstance(item, dict) and item.get("note"))
    return " ".join(parts)


def life_file_path(directory: Path, scope: Any) -> Path:
    """One file per server, world and bot; the name stays readable."""
    readable = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(scope.bot_id))[:48] or "bot"
    return Path(directory) / f"{readable}-{scope.key[:16]}.json"


def rebind_life_files(directory: Path, old: Any, new: Any, *, dry_run: bool) -> list[dict]:
    """Rename the profile, project log and world record, refusing any occupied destination.

    Hard-link then unlink implements a same-directory rename without the
    overwrite race of os.rename. Undo completed moves if a later move fails.
    """
    if old.server_id != new.server_id or old.bot_id != new.bot_id or old.world_id == new.world_id:
        raise ValueError("rebind requires the same server and bot, and different world ids")
    source = life_file_path(directory, old)
    target = life_file_path(directory, new)
    pairs = [(source, target)] + [(source.with_suffix(suffix), target.with_suffix(suffix))
                                  for suffix in (".project-log.jsonl", ".world.jsonl")]
    plan = []
    for before, after in pairs:
        if os.path.lexists(after):
            raise FileExistsError(f"refusing to overwrite life file: {after}")
        if os.path.lexists(before) and (before.is_symlink() or not before.is_file()):
            raise ValueError(f"life source must be a regular file: {before}")
        plan.append({"from": str(before), "to": str(after), "exists": before.exists()})
    if dry_run:
        return plan
    completed = []
    try:
        for before, after in pairs:
            if before.exists():
                os.link(before, after)
                completed.append((before, after))
                before.unlink()
    except OSError:
        for before, after in reversed(completed):
            if not before.exists():
                os.link(after, before)
            after.unlink()
        raise
    return plan


class LifeStore:
    """Versioned life profile and project log for one ``RuntimeScope``.

    Writes go through a temporary file and a rename, so a crash never leaves a
    half-written profile.  ``changes`` keeps the reasons of the last
    ``KEPT_CHANGES`` revisions; project results are program-written facts and
    live in a separate append-only log beside the profile, and so does the
    Body's record of its places (``world``).

    Written on the event loop, the files are written by a background thread
    (FileWriter) and reads take the queued profile text first; a hard crash
    loses what is still queued, the last few tens of milliseconds.
    """

    def __init__(self, directory: Path, scope: Any, *, seed_path: str | None = None) -> None:
        self.path = life_file_path(directory, scope)
        self.log_path = self.path.with_suffix(".project-log.jsonl")
        self.world = WorldRecord(self.path.with_suffix(".world.jsonl"))
        # The profile, the project log and the need events are written off the event loop (FileWriter).
        self._writer = FileWriter("life-writer")
        # The profile text a queued write will put in the file; reads take it until the file has it.
        self._pending: str | None = None
        self._pending_revision = 0
        self._pending_lock = threading.Lock()
        # What deviated on each need and which Body steps ended, appended and never removed (wake_channel.py).
        self.need_events = EventLog(self.path.with_suffix(".need-events.jsonl"), writer=self._writer)
        self.scope = scope
        self._lock = threading.Lock()
        self._results: dict[str, list[dict[str, Any]]] = {}
        self._events: dict[str, list[dict[str, Any]]] = {}
        # Finished items that left the ladder, by id: when, why and how they were written.
        self._archive: dict[str, dict[str, Any]] = {}
        # Each item's account over its whole log: runs, time, how they ended, rewrites.
        self._accounts: dict[str, dict[str, Any]] = {}
        # Each item's runs with this method: how many, the last
        # end, and the items they gained (None until a run says what changed).
        self._since_written: dict[str, dict[str, Any]] = {}
        # Each need's last tries (KEPT_TRIES): the way, how it ended, as a fact;
        # from its own runs and the Agent's calls attached to it.
        self._tries: dict[str, list[dict[str, Any]]] = {}
        # Each need's opened_at and closed_at: when the Agent first wrote it or its
        # gap opened again, and when its gap last reached 0 (program facts).
        self._need_marks: dict[str, dict[str, Any]] = {}
        self._load_recent()
        self._reconcile_restart()
        if not self.path.exists():
            seed = load_profile(seed_path)
            if seed:
                try:
                    profile = normalize_profile(seed, partial=True)
                    places = legacy_site_places(seed)
                except LifeProfileError:
                    profile = None
                if profile is not None:
                    self._write({"revision": 1, "profile": profile, "changes": [
                        {"revision": 1, "at": _now(), "author": "user_file",
                         "reason": "imported from MINEBOT_LIFE_PROFILE"}]})
                    self.world.mark_places(places)

    def flush(self, timeout_s: float = 2.0) -> None:
        """Wait until every queued write of the profile, the logs and the place record is in its file."""
        self._writer.flush(timeout_s)
        self.world.flush(timeout_s)

    # -- reads -------------------------------------------------------------

    def version(self) -> tuple[int, int] | None:
        """Track the same profile that read() returns, including edits queued for disk."""
        with self._pending_lock:
            if self._pending is not None:
                return -1, self._pending_revision
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def read(self) -> dict[str, Any]:
        """The record with the home and outposts in the profile, as the world record's marks hold them."""
        with self._lock:
            return self._with_sites(self._read())

    def _with_sites(self, record: dict[str, Any]) -> dict[str, Any]:
        record["profile"] = {**record["profile"], **self.world.sites()}
        return record

    def profile(self) -> dict[str, Any]:
        return self.read()["profile"]

    def project_results(self, project_id: str | None = None, *, limit: int = 3) -> list[dict[str, Any]]:
        """The last results (rows with an outcome) of one project, oldest first."""
        if project_id is not None and limit <= KEPT_PROJECT_ROWS:
            with self._lock:
                rows = [dict(row) for row in self._results.get(project_id, ())]
            return rows[-limit:]
        try:
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        rows: list[dict[str, Any]] = []
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (isinstance(row, dict) and "outcome" in row
                    and (project_id is None or row.get("project") == project_id)):
                rows.append(row)
                if len(rows) >= limit:
                    break
        return list(reversed(rows))

    def project_state(self, project: Mapping[str, Any]) -> dict[str, Any]:
        """The program's run state of one ladder item, from its log rows
        (PROJECT_RUN_STATES).

        offerable: never run, ended for a reason that is not the item's own
        (taken by the Agent's call, a restart), changed by the Agent since, or
        a standing item that completed.  running: started, not ended.
        stalled, failed, put_down: how its last run ended; none is a lock, and
        the frames offer it again as PROJECT_RUN_STATES says, the Agent's own
        items as the Body's.  completed: done once.  stopped_by_agent: the
        Agent ended the run itself.
        ran_once: a one-shot item (one_shot) whose run has ended, whatever the outcome.
        ``off_ladder`` says why a finished item leaves the ladder.
        """
        with self._lock:
            return self._state(project)

    def earlier_like(self, project_id: str, intent: Any, *, limit: int = 3) -> list[dict[str, Any]]:
        """Items written before under other ids with much the same intent, and how they went.

        The same intent can be rebuilt under many ids, and each new id begins
        with no history. Only for
        an id never written before; the closest first: same id apart from a
        number, then the most shared words of the intent.
        """
        with self._lock:
            live = [item for item in self._read()["profile"].get("projects") or [] if isinstance(item, Mapping)]
            if project_id in self._archive or any(item.get("id") == project_id for item in live):
                return []
            candidates = [(item, None) for item in live]
            candidates += [(entry.get("item"), entry) for entry in self._archive.values()
                           if isinstance(entry.get("item"), Mapping)]
            words, stem = _intent_words(intent), _id_stem(project_id)
            scored = []
            for item, entry in candidates:
                other = str(item.get("id") or "")
                shared = len(words & _intent_words(item.get("intent")))
                same_stem = bool(stem) and _id_stem(other) == stem
                if same_stem or shared >= 3 or (shared >= 2 and shared * 2 >= len(words)):
                    scored.append((same_stem, shared, item, entry))
            scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
            out = []
            for _stem, _shared, item, entry in scored[:limit]:
                row = {"id": item.get("id"), "intent": item.get("intent")}
                if entry is None:
                    row["where"] = "on your ladder now, " + str(self._state(item).get("state"))
                else:
                    row["where"] = f"left the ladder ({entry.get('why')})"
                kept = self._accounts.get(str(item.get("id")))
                if kept:
                    row["runs"] = len(kept.get("ends") or []) if "runs" not in kept else kept["runs"]
                    if kept.get("ends"):
                        row["last_end"] = copy.deepcopy(kept["ends"][-1])
                out.append(row)
            return out

    def finished_items(self) -> list[dict[str, Any]]:
        """Items that left the ladder, newest first: id, intent, why, when, last result."""
        with self._lock:
            entries = sorted(self._archive.items(), key=lambda pair: str(pair[1].get("at") or ""), reverse=True)
            out = []
            for item_id, entry in entries[:SHOWN_FINISHED]:
                item = entry.get("item") if isinstance(entry.get("item"), Mapping) else {}
                row = {"id": item_id, "intent": item.get("intent"), "why": entry.get("why"), "at": entry.get("at")}
                last = (self._results.get(item_id) or [None])[-1]
                if last is not None:
                    row["last_result"] = dict(last)
                out.append(row)
        for row in out:
            row["account"] = self.project_account(row["id"])
        return out

    def project_account(self, project_id: str) -> dict[str, Any]:
        """One item's account from its whole log.

        runs and seconds over every run; outcomes by kind; the last three
        ends (outcome, the step it stopped on or the reason); same_end_twice
        when the last two runs ended at the same step for the same reason,
        compared word for word; rewrites: the Agent's writes after the first.
        It is for the Agent alone; Decision's frames never carry it.
        """
        with self._lock:
            kept = self._accounts.get(project_id)
            if kept is None:
                return {"runs": 0, "seconds": 0.0, "outcomes": {}, "ends": [], "rewrites": 0}
            account = copy.deepcopy(kept)
            last = self._since_written.get(project_id, {}).get("last") or {}
        account["rewrites"] = max(0, account.pop("writes") - 1)
        if last.get("work_record_id") and not last.get("unchanged_failure"):
            return account  # Never reclassify two outstanding goals as one repeated operational failure.
        last_two = [_end_cause(end) for end in account["ends"][-2:]]
        if len(last_two) == 2 and last_two[0] is not None and last_two[0] == last_two[1]:
            account["same_end_twice"] = account["ends"][-1].get("step") or {"reason": last_two[1][1]}
        return account

    def need_marks(self, project_id: str) -> dict[str, Any]:
        """When the need was opened and, if its gap is 0 now, closed."""
        with self._lock:
            return dict(self._need_marks.get(project_id) or {})

    def note_gap(self, project_id: str, gap: Any) -> str | None:
        """The need's gap as a frame counted it: the log keeps when it reaches 0
        (need_closed) and when it opens again (need_opened); nothing otherwise."""
        if not isinstance(gap, (int, float)) or isinstance(gap, bool):
            return None
        with self._lock:
            marks = self._need_marks.get(project_id) or {}
            closed = bool(marks.get("closed_at"))
            if closed and gap > 0 and marks.get("batch"):
                return None
        event = "need_closed" if gap <= 0 and not closed else "need_opened" if gap > 0 and closed else None
        if event is not None:
            try:
                self.record_project_event(project_id, event, gap=gap)
            except OSError:
                with self._lock:
                    self._remember({"at": _now(), "project": project_id, "event": event, "gap": gap})
        return event

    def tries(self, project_id: str) -> list[dict[str, Any]]:
        """The need's last tries, oldest first: {at, way, outcome, fact, times}."""
        with self._lock:
            return copy.deepcopy(self._tries.get(project_id) or [])

    def _state(self, project: Mapping[str, Any]) -> dict[str, Any]:
        rows = self._rows(str(project.get("id")))
        # A measured batch closes on observed stock, never an unverified end of its program.
        name, since = _run_state(rows, standing=standing_item(project) or batch_item(project), body=body_item(project))
        if batch_item(project) and name != "running":
            closed = self._need_marks.get(str(project["id"]), {}).get("closed_at")
            if closed:
                name, since = "completed", closed
        if name not in ("running", "completed") and one_shot(project) and _ran(rows):
            # Made from one call of the Agent's: its run was the whole of it.
            name = "ran_once"
        state: dict[str, Any] = {"state": name}
        if since is not None:
            state["since"] = since
        result = next((row for row in reversed(rows) if "outcome" in row), None)
        if result is not None:
            state["last_result"] = dict(result)
            # Nothing has happened to the item since that end: no new start,
            # no Agent change, no restart.
            state["ended_last"] = rows[-1] is result
        off = off_ladder(project, state)
        if off is not None:
            state["off_ladder"] = off
        return state

    def has_project_room(self, record: Mapping[str, Any]) -> bool:
        """An end in the run log can make room without changing the profile revision."""
        with self._lock:
            live, _ = self._take_finished(record["profile"].get("projects", []), seen=self._seen(record), reserve=1)
            return len(live) < MAX_PROJECTS

    def _take_finished(self, projects: list[dict[str, Any]], *, keep: str | None = None,
                       seen: str | None = None, reserve: int = 0
                       ) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], str]]]:
        """Split the ladder into live items and finished ones that leave it now.

        Called inside the Agent's own write, so the revision only moves when
        the Agent writes; ``keep`` is the item that write is about.  ``seen``
        is when the Agent last wrote before this write: an item that completed
        past a reported step stays until the Agent has seen it, and it has
        once it wrote after that end.  A ladder over its size makes room with
        the items whose last run ended longest ago without completing; the log
        keeps them, and writing one's id again brings it back. Without this
        the Agent has to clear one by hand.
        """
        live: list[dict[str, Any]] = []
        leaving: list[tuple[dict[str, Any], str]] = []
        aside: list[tuple[str, dict[str, Any]]] = []
        for item in projects:
            state = {} if item.get("id") == keep else self._state(item)
            why = state.get("off_ladder")
            if (why is None and state.get("state") == "completed" and seen is not None
                    and str(state.get("since") or "") < seen):
                why = "completed"
            if why is None:
                live.append(item)
                if state.get("state") in ENDED_STATES:
                    aside.append((str(state.get("since") or ""), item))
            else:
                leaving.append((item, why))
        for _since, item in sorted(aside, key=lambda pair: pair[0])[:max(0, len(live) + reserve - MAX_PROJECTS)]:
            live.remove(item)
            leaving.append((item, "ended_room"))
        return live, leaving

    @staticmethod
    def _seen(record: Mapping[str, Any]) -> str | None:
        """When the profile was last written before this write."""
        changes = record.get("changes") or []
        return str(changes[-1].get("at")) if changes and isinstance(changes[-1], Mapping) and changes[-1].get("at") else None

    @staticmethod
    def _left(leaving: list[tuple[dict[str, Any], str]]) -> list[dict[str, Any]]:
        """What the Agent hears of the items that left with its write."""
        return [{"id": item.get("id"), "intent": item.get("intent"), "why": why} for item, why in leaving]

    def _archived(self, leaving: list[tuple[dict[str, Any], str]]) -> None:
        """The log keeps each finished item as it was written; the same id written again brings it back."""
        for item, why in leaving:
            row = {"at": _now(), "project": str(item["id"]), "event": "archived", "why": why,
                   "item": json.loads(json.dumps(item))}
            try:
                with self._lock:
                    self._append(row)
            except OSError:
                with self._lock:
                    self._remember(row)

    # -- writes ------------------------------------------------------------

    def update(self, changes: Mapping[str, Any], *, expected_revision: int, reason: str,
               author: str = "agent", stance_facts: Mapping[str, Any] | None = None) -> dict[str, Any]:
        unknown = set(changes) - set(PROFILE_FIELDS) - {STANCE_WHERE}
        if unknown:
            raise LifeProfileError(
                f"unknown profile fields {sorted(unknown)}; use {list(PROFILE_FIELDS)} "
                "(projects change through update_life_project)")
        if not changes:
            raise LifeProfileError("no changes given")
        with self._lock:
            record = self._read()
            self._check_revision(record, expected_revision)
            profile = dict(record["profile"])
            places = (self._checked_places(changes[PLACES_FIELD]) if changes.get(PLACES_FIELD) is not None else [])
            for key, value in changes.items():
                if key in (STANCE_WHERE, PLACES_FIELD):
                    continue
                if key == "posture" and value is not None:
                    value = _merged_posture(profile.get(key), value)
                if value is None:
                    profile.pop(key, None)
                else:
                    profile[key] = value
            if "stance" in changes:
                # A cleared stance ends a ladder item's stance too; a new one replaces it by its time.
                if changes["stance"] is None and record["profile"].get("stance") is not None:
                    profile["stance_cleared_at"] = _now()
                else:
                    profile.pop("stance_cleared_at", None)
            profile = normalize_profile(profile, partial=True)
            notes = _stance_where(profile, changes, stance_facts) if STANCE_WHERE in changes else []
            if "rules" in changes:
                notes += [note for index, rule in enumerate(profile.get("rules") or [], start=1)
                          for note in number_reminder(rule.get("when"), rule.get("where"), f"rule {index}")]
            _stamp_belongings(profile, record["profile"])
            leaving: list[tuple[dict[str, Any], str]] = []
            if profile.get("projects"):
                profile["projects"], leaving = self._take_finished(profile["projects"])
                if not profile["projects"]:
                    profile.pop("projects")
            committed = self._commit(record, profile, reason=reason, author=author, wrote={"fields": sorted(changes)})
            # The Agent's places are kept as marks on them in the world record.
            self.world.mark_places(places)
            committed = self._with_sites(committed)
            if places:
                written = {entry["id"] for entry in places}
                committed["places_written"] = [mark for mark in self.world.marks() if mark["id"] in written]
        self._archived(leaving)
        if notes:
            committed["where_notes"] = notes
        return committed

    def _checked_places(self, items: Any) -> list[dict[str, Any]]:
        """update_life places, checked against the marks held: each item says where (at: a point, a place's
        name or its id) and what it writes; a name is one place's."""
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_PLACES_WRITTEN:
            raise LifeProfileError(f"places must be a list of 1 to {MAX_PLACES_WRITTEN} places")
        marks = {mark["id"]: mark for mark in self.world.marks()}
        names = {str(mark["name"]).casefold(): mark["id"] for mark in marks.values() if mark.get("name")}
        # Resolve later edits against earlier ones without changing the world record until all pass.
        edits: dict[str, dict[str, Any]] = {}
        for index, item in enumerate(items):
            where = f"places[{index}]"
            if not isinstance(item, Mapping):
                raise LifeProfileError(f"{where} must be an object with at and what you write on the place")
            entry = _place_at(item.get("at"), item.get("dimension"), names, marks, where)
            given = set(item) - {"at", "dimension"}
            unknown = given - {"name", "note", "role", "area", "arrivals", "holds", "gone"}
            if unknown:
                raise LifeProfileError(f"{where} has unknown fields {sorted(unknown)}")
            if not given:
                raise LifeProfileError(f"{where} writes nothing on the place: give a name, note, role, area, "
                                       "arrivals, holds or gone")
            if "name" in item:
                entry["name"] = None if item["name"] is None else _text(item["name"], f"{where}.name",
                                                                         limit=MAX_PLACE_NAME_CHARS)
                other = names.get(str(entry["name"] or "").casefold())
                if other is not None and other != entry["id"]:
                    raise LifeProfileError(f"{where}.name {entry['name']!r} is already the name of the place "
                                           f"{other} (a name is one place's). To move it, set name to null at {other} "
                                           "first in this list.")
                old_name = marks.get(entry["id"], {}).get("name")
                if old_name:
                    names.pop(old_name.casefold(), None)
                if entry["name"] is not None:
                    names[entry["name"].casefold()] = entry["id"]
            if "note" in item:
                entry["use"] = None if item["note"] is None else _text(item["note"], f"{where}.note",
                                                                        limit=MAX_PLACE_NOTE_CHARS)
            if "role" in item:
                if item["role"] is not None and item["role"] not in PLACE_ROLES:
                    raise LifeProfileError(f"{where}.role is home, camp or null")
                entry["role"] = item["role"]
            if "area" in item:
                entry["area"] = None if item["area"] is None else _area(item["area"], f"{where}.area")
            if "arrivals" in item:
                arrivals = item["arrivals"]
                if arrivals is not None and (not isinstance(arrivals, list) or len(arrivals) > MAX_HOME_ARRIVALS):
                    raise LifeProfileError(f"{where}.arrivals must be a list of at most {MAX_HOME_ARRIVALS} positions")
                entry["arrivals"] = None if not arrivals else [
                    _point(point, f"{where}.arrivals[{number}]") for number, point in enumerate(arrivals)]
            if "holds" in item:
                entry["holds"] = None if not item["holds"] else _holds(item["holds"], f"{where}.holds")
            if "gone" in item:
                entry["gone"] = {"t": round(time.time(), 3), "at": _now()} if item["gone"] else None
            marks[entry["id"]] = {**marks.get(entry["id"], {}), **entry}
            edits.setdefault(entry["id"], {}).update(entry)
        out = list(edits.values())
        if sum(1 for entry in out if entry.get("role") == "home") > 1:
            raise LifeProfileError("places names two homes in one write; a home is one place")
        if len(marks) > MAX_AGENT_PLACES:
            raise LifeProfileError(f"you keep at most {MAX_AGENT_PLACES} places; mark one gone or take its words "
                                   "off before naming another")
        return out

    def _check_place_name(self, name: str, where: str) -> None:
        """A ladder item's place names one of the Agent's places; else the closest names are said."""
        names = {str(mark["name"]).casefold(): str(mark["name"]) for mark in self.world.marks()
                 if mark.get("name") and not mark.get("gone")}
        if name.casefold() in names:
            return
        close = difflib.get_close_matches(name.casefold(), list(names), n=3, cutoff=0.4)
        raise LifeProfileError(f"{where}: no place of yours is named {name!r}"
                               + (f"; the closest names are {', '.join(repr(names[key]) for key in close)}" if close
                                  else "; name a place first with update_life places"))

    def update_project(self, operation: str, project: Mapping[str, Any], *, expected_revision: int,
                       reason: str, live_edit: bool = False, check_write: Callable[[Mapping[str, Any], Mapping[str, Any]], None] | None = None,
                       author: str = "agent", before: str | None = None, initial_why: str = "",
                       check_ladder: Callable[[list[dict[str, Any]], Mapping[str, Any] | None], None] | None = None,
                       ) -> dict[str, Any]:
        if operation not in {"upsert", "remove", "retire"}:
            raise LifeProfileError("operation must be 'upsert', 'remove' or 'retire'")
        if operation == "retire" and not reason.strip():
            raise LifeProfileError("retire keeps the need in your history with why you retired it: give the reason")
        project_id = str(project.get("id") or "")
        if len(project_id) > 48:
            raise LifeProfileError(f"project.id is {len(project_id)} characters; the limit is 48")
        if not _PROJECT_ID.fullmatch(project_id):
            raise LifeProfileError("project id must be 1-48 lowercase letters, digits or '-'")
        with self._lock:
            record = self._read()
            independent = project_id if operation in {"upsert", "retire"} and before is None else None
            # Revoking one unchanged method does not overwrite posture, rules or notes.
            # A replacement of the target, a missing change or a reordering still conflicts.
            revoking = (independent is not None and (operation == "retire" or project.get("status") == "paused")
                          and set(project) <= {"id", "status", "reason"}
                          and any(p.get("id") == project_id for p in record["profile"].get("projects", ())))
            self._check_revision(record, expected_revision, independent, revoking=revoking)
            profile = dict(record["profile"])
            projects = [item for item in profile.get("projects") or [] if item.get("id") != project_id]
            if operation == "upsert":
                previous = next((item for item in profile.get("projects") or []
                                 if item.get("id") == project_id), None)
                given = {key: value for key, value in project.items() if value is not None}
                if "code" in given or "timeout_s" in given:
                    raise LifeProfileError('Put the code and its timeout in project.program: '
                                           '{"id": "' + project_id + '", "program": {"code": "...", "timeout_s": 60}}. '
                                           'The previous method was not changed.')
                if "work" in given:
                    raise LifeProfileError(f"{project_id}.work is not a how any more: write the item's how as "
                                           "program {code, timeout_s}.")
                # One sentence each for what this write gives; items written
                # before the limit keep theirs until rewritten.
                for key in ("intent", "when"):
                    if isinstance(given.get(key), str) and len(given[key]) > MAX_INTENT_CHARS:
                        raise LifeProfileError(f"{project_id}.{key} is {len(given[key])} characters; the limit is "
                                               f"{MAX_INTENT_CHARS}. {_SENTENCE_HINT}")
                # A finished item written again comes back as it was, with its
                # history, unless the write marks it done.
                finished = previous is None or self._state(previous).get("off_ladder") is not None
                # An intent can stand alone on the ladder. Infer creation only
                # for a fresh id, under the same lock as archive lookup.
                fresh = previous is None and project_id not in self._archive and given.get("intent")
                if live_edit and not fresh and (finished or call_item(previous) or not given.keys() - {"id"}):
                    raise LifeProfileError("Specify operation (upsert, remove or retire), edit a live project, or give a fresh id and intent.")
                if previous is None:
                    archived = (self._archive.get(project_id) or {}).get("item")
                    previous = dict(archived) if isinstance(archived, Mapping) else {}
                if finished and previous and "status" not in given:
                    previous = {**previous, "status": "active"}
                # A scalar edit of a live item preserves the identity of its method or
                # measurement, including the original site. Never infer from an archive.
                if not finished and not call_item(previous):
                    for field, scalar, required in (("measure", "target", "count"), ("program", "timeout_s", "code")):
                        patch, old = given.get(field), previous.get(field)
                        if (isinstance(patch, Mapping) and set(patch) == {scalar}
                                and isinstance(old, Mapping) and required in old):
                            given[field] = {**old, **patch}
                merged = {**previous, **given}
                # Choose semantics once on a new measured project. Reading an old save or editing
                # its notes must never change the meaning of an existing reserve.
                measure = merged.get("measure")
                # Replacing an implicit stock count with a construction check
                # also introduces a new acceptance condition.
                old_measure = previous.get("measure") or {}
                if (isinstance(measure, Mapping) and merged.get("standing") is None
                        and not ("holds" in old_measure or "box" in old_measure)
                        and ("holds" in measure or "box" in measure)):
                    merged["standing"] = False
                if not previous and initial_why:
                    merged.setdefault("why", initial_why[:MAX_TEXT_CHARS])
                if "one_shot" not in given:
                    # Written by the Agent itself: its own item, not a one-shot nor a call's step.
                    merged.pop("one_shot", None)
                    merged.pop("one_call", None)
                    if _GENERATED_ID.fullmatch(project_id):
                        merged["one_shot"] = False
                notes = []
                if ("when" in given and "where" not in given and merged.get("where") is not None
                        and given["when"] != previous.get("when")):
                    # A where says the same condition as when; the old one may not say the new.
                    merged.pop("where")
                    notes.append(f"{project_id}.where was left out: when changed without a where, so the old where "
                                 "may not say the new condition; write where again beside when to have it checked.")
                if given.get("place") == "":
                    merged.pop("place", None)
                # Old saves may have dormant rules meant only for a future program.
                # Only an explicit new write can authorize them as independent calls.
                if "rules" in given and author == "agent":
                    merged["decision_calls"] = bool(given["rules"])
                checked = normalize_project(merged, profile)
                if "place" in given and checked.get("place"):
                    self._check_place_name(checked["place"], f"{project_id}.place")
                if given.get("status") == "done" and checked.get("measure"):
                    raise LifeProfileError(
                        f"{project_id} has a measure: it closes by its measure, when the count reaches the target, "
                        "and whether it is met is judged against what it says. To stop pursuing it, retire it "
                        "(operation retire) with why.")
                notes += project_where_problems(checked)
                notes += phase_reminder(checked)
                notes += number_reminder(checked.get("when"), checked.get("where"), f"{project_id}.when")
                notes += [note for index, rule in enumerate(checked.get("rules") or [], start=1)
                          for note in number_reminder(rule.get("when"), rule.get("where"), f"{project_id} rule {index}")]
                if check_write is not None:
                    check_write(checked, profile)
                if before is not None:
                    # Order is priority: insert or move the item in front of another.
                    if before == project_id:
                        raise LifeProfileError("before must name another project, not this one")
                    position = next((index for index, item in enumerate(projects)
                                     if item.get("id") == before), None)
                    if position is None:
                        raise LifeProfileError(f"before names no project {before!r}")
                else:
                    position = next((index for index, item in enumerate(profile.get("projects") or [])
                                     if item.get("id") == project_id), len(projects))
                projects.insert(position, checked)
                _check_open_needs(projects, profile.get("projects") or [])
            elif before is not None:
                raise LifeProfileError("before only applies to upsert")
            elif operation == "retire":
                retired = next((item for item in profile.get("projects") or [] if item.get("id") == project_id), None)
                if retired is None:
                    raise LifeProfileError(f"no project {project_id!r}")
            elif len(projects) == len(profile.get("projects") or []):
                raise LifeProfileError(f"no project {project_id!r}")
            # Finished items leave with this write; one the Agent marks done leaves now.
            keep = project_id if operation == "upsert" and checked.get("status") != "done" else None
            projects, leaving = self._take_finished(projects, keep=keep, seen=self._seen(record))
            if operation == "retire":
                # Off the ladder and into the history, with the Agent's why.
                leaving.append((retired, f"retired: {reason.strip()[:MAX_TEXT_CHARS]}"))
            if len(projects) > MAX_PROJECTS:
                raise LadderFull(
                    f"at most {MAX_PROJECTS} projects on the ladder; finished ones, and the ones that ended longest "
                    "ago without completing, leave by themselves, so remove or mark done an item you no longer mean "
                    "to do")
            if check_ladder is not None:
                # The ladder as it will be after this write: what stays mounted.
                check_ladder(projects, checked if operation == "upsert" else None)
            profile["projects"] = projects
            if not projects:
                profile.pop("projects")
            committed = self._commit(record, normalize_profile(profile, partial=True), reason=reason, author=author,
                                     wrote={"project": project_id, **({"ordered": True} if before else {})})
            if operation == "upsert" and keep is not None:
                self._changed_locked(project_id, committed["revision"], keep_method="program" not in given and not ("rules" in given and checked.get("decision_calls")),
                                     batch=batch_item(checked), reset_gap=bool(finished or
                                         checked.get("measure") != previous.get("measure") or
                                         batch_item(previous) != batch_item(checked)))
        self._archived(leaving)
        if leaving:
            committed["left_ladder"] = self._left(leaving)
        if operation == "upsert" and notes:
            committed["where_notes"] = notes
        return committed

    def put_delegated(self, plan: Mapping[str, Any], program: Mapping[str, Any], *, item_id: str | None = None,
                      after: str | None = None, serves: str | None = None, one_call: bool = False) -> dict[str, Any]:
        """A program that takes the Body at its first Body function becomes one ladder item, with
        that program as its how.

        It goes to the top, or right after ``after`` (the Agent's own item
        running now).  Without an id it gets ``work-<n>``, never one a
        finished item had.  Finished items leave the ladder with this write,
        as with every write of the Agent's.
        """
        item = {"intent": str(plan.get("goal") or "").strip(), "program": dict(program), "status": "active"}
        if serves is not None:
            # The need the Agent's call was for: its run is a try on that need.
            item["serves"] = serves
        if one_call:
            # Made from one Body call of the Agent's: a step, not a need (call_item).
            item["one_call"] = True
        if len(item["intent"]) > MAX_INTENT_CHARS:
            raise LifeProfileError(
                f"goal is {len(item['intent'])} characters; the limit is {MAX_INTENT_CHARS}: the goal is the "
                f"intent of the plan's ladder item. {_SENTENCE_HINT}")
        with self._lock:
            record = self._read()
            profile = dict(record["profile"])
            projects = list(profile.get("projects") or [])
            if item_id is None:
                taken = {str(row.get("id")) for row in projects} | set(self._archive)
                number = 1 + max((int(match.group(1)) for name in taken
                                  if (match := _GENERATED_ID.fullmatch(name))), default=0)
                item_id = f"work-{number}"
            elif not _PROJECT_ID.fullmatch(item_id):
                raise LifeProfileError("id must be 1-48 lowercase letters, digits or '-'")
            if _GENERATED_ID.fullmatch(item_id):
                # Made from this one call: once its run ends it is finished (one_shot).
                item["one_shot"] = True
            projects = [row for row in projects if row.get("id") != item_id]
            checked = normalize_project({"id": item_id, **item}, profile)
            position = next((index + 1 for index, row in enumerate(projects) if row.get("id") == after), 0)
            projects.insert(position, checked)
            _check_open_needs(projects, profile.get("projects") or [])
            projects, leaving = self._take_finished(projects, keep=item_id, seen=self._seen(record))
            if len(projects) > MAX_PROJECTS:
                raise LadderFull(
                    f"your plan ladder is full ({MAX_PROJECTS} items); finished ones, and the ones that ended longest "
                    "ago without completing, leave by themselves, so remove or mark done an item you no longer mean "
                    "to do with update_life_project")
            profile["projects"] = projects
            committed = self._commit(record, normalize_profile(profile, partial=True),
                                     reason=f"body program: {item['intent']}", author=WORK_AUTHOR,
                                     wrote={"project": item_id})
            self._changed_locked(item_id, committed["revision"])
        self._archived(leaving)
        if leaving:
            committed["left_ladder"] = self._left(leaving)
        committed["item_id"] = item_id
        return committed

    def record_project_result(self, project_id: str, result: Mapping[str, Any]) -> None:
        row = {"at": _now(), **json.loads(json.dumps(result, default=str)), "project": project_id}
        with self._lock:
            self._append(row)

    def record_project_event(self, project_id: str, event: str, **fields: Any) -> None:
        """A run event without an outcome: started (with who), agent_changed, restart."""
        self.record_project_result(project_id, {"event": event, **fields})

    def handoff_method(self, need_id: str, revision: int | None, observation: str) -> bool:
        """Only the author of the still-current method can retire it independently of the goal."""
        with self._lock:
            if revision is None or self._need_marks.get(need_id, {}).get("method_revision") != revision:
                return False
            self._append({"at": _now(), "event": "method_handoff", "project": need_id,
                          "revision": revision, "observation": observation})
            return True

    def record_try(self, need_id: str, row: Mapping[str, Any], *, by: str) -> None:
        """A try on a need made outside its own runs (one of the Agent's calls
        attached to it): the end row of that run, kept as the need's try."""
        from minebot.app import ledger

        entry = ledger.try_entry(row)
        if entry is not None:
            self.record_project_event(need_id, "try", **entry, by=by)

    # -- internals ---------------------------------------------------------

    def _changed_locked(self, project_id: str, revision: int, *, keep_method: bool = False,
                        batch: bool = False, reset_gap: bool = False) -> None:
        # The profile is already committed: a log that cannot be written must
        # not turn that into a failed call (the revision has moved on).  The
        # run state still learns of the change from memory.
        row = {"at": _now(), "event": "agent_changed", "revision": revision, "project": project_id}
        if keep_method:
            row["keep_method"] = True
        if batch:
            row["batch"] = True
        if reset_gap:
            row["reset_gap"] = True
        try:
            self._append(row)
        except OSError:
            self._remember(row)

    def _append(self, row: dict[str, Any]) -> None:
        self._writer.write(self._append_line, json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        self._remember(row)

    def _append_line(self, line: str) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line)

    def _remember(self, row: Mapping[str, Any]) -> None:
        project = str(row.get("project"))
        if ("outcome" in row and row.get("method_revision") is not None
                and row["method_revision"] != self._need_marks.get(project, {}).get("method_revision")):
            # The raw end is durable. Release its running state without applying its
            # verdict, gains, or retry history to the newly authored method.
            self._events.pop(project, None)
            self._results.pop(project, None)
            return
        self._tally(project, row)
        self._note_try(project, row)
        event = row.get("event")
        if event == "agent_changed":
            # opened_at: first written; written_at: when the Agent last wrote or confirmed it.
            marks = self._need_marks.setdefault(project, {"opened_at": row.get("at")})
            marks.update(written_at=row.get('at'), revision=row.get('revision'))
            if row.get("reset_gap"):
                marks.pop("closed_at", None)
                marks["opened_at"] = row.get("at")
            if row.get("batch"):
                marks["batch"] = True
            else:
                marks.pop("batch", None)
            # A change of notes, priority or measure can coincide with a
            # finding in flight. Only writing a program authorizes its reuse.
            if not row.get("keep_method") or "method_revision" not in marks:
                marks["method_revision"] = row.get("revision")
                marks.pop("method_handoff", None)
        elif event == "method_handoff":
            marks = self._need_marks.get(project)
            if marks and marks.get("method_revision") == row.get("revision"):
                marks["method_handoff"] = row["observation"]
            return
        elif event in ("need_closed", "need_opened"):
            marks = self._need_marks.setdefault(project, {})
            if event == "need_closed":
                marks["closed_at"] = row.get("at")
            else:
                marks.pop("closed_at", None)
                marks["opened_at"] = row.get("at")
        if event in ("try", "need_closed", "need_opened"):
            return  # facts on the need, not run events
        if "outcome" in row:
            marks = self._need_marks.get(project, {})
            if (marks.get("batch") and row.get("goal_verdict") == "proven"
                    and (row.get("goal_facts") or {}).get("gap") == 0):
                marks.setdefault("closed_at", row.get("at"))
            kept = self._results.setdefault(project, [])
            kept.append(dict(row))
            del kept[:-KEPT_PROJECT_ROWS]
            self._events.pop(project, None)
        else:
            if row.get("event") == "archived" and isinstance(row.get("item"), Mapping):
                self._archive[project] = {key: row.get(key) for key in ("at", "why", "item")}
            elif row.get("event") == "agent_changed":
                self._archive.pop(project, None)
            events = self._events.setdefault(project, [])
            if row.get("event") == "agent_changed" and _run_state(self._rows(project), standing=False)[0] == "running":
                return  # changes apply between runs; the log still has the row
            events.append(dict(row))
            del events[:-KEPT_PROJECT_EVENTS]

    def _note_try(self, project: str, row: Mapping[str, Any]) -> None:
        """The need's last tries: an end row of its own run, or a try row of an attached call.
        The same way ending the same way again is counted on the last try."""
        from minebot.app import ledger

        if row.get("event") == "try":
            entry = {key: row.get(key) for key in ("at", "way", "outcome", "fact", "by") if row.get(key) is not None}
        elif "outcome" in row:
            entry = ledger.try_entry(row)
        else:
            return
        if not entry:
            return
        kept = self._tries.setdefault(project, [])
        last = kept[-1] if kept else None
        if last is not None and last.get("way") == entry.get("way") and last.get("fact") == entry.get("fact"):
            last["times"] = int(last.get("times") or 1) + 1
            last["at"] = entry.get("at")
            return
        kept.append({**entry, "times": 1})
        del kept[:-KEPT_TRIES]

    def _tally(self, project: str, row: Mapping[str, Any]) -> None:
        account = self._accounts.setdefault(
            project, {"runs": 0, "seconds": 0.0, "outcomes": {}, "ends": [], "writes": 0})
        if "outcome" in row:
            outcome = str(row.get("outcome"))
            account["runs"] += 1
            if isinstance(row.get("duration_s"), (int, float)):
                account["seconds"] = round(account["seconds"] + float(row["duration_s"]), 1)
            account["outcomes"][outcome] = account["outcomes"].get(outcome, 0) + 1
            end: dict[str, Any] = {"outcome": outcome, "at": row.get("at")}
            if isinstance(row.get("stopped_at"), Mapping):
                end["step"] = dict(row["stopped_at"])
            elif row.get("reason"):
                end["reason"] = str(row["reason"])[:200]
            if isinstance(row.get("inventory_change"), Mapping):
                end["inventory_change"] = dict(row["inventory_change"])
            account["ends"] = [*account["ends"], end][-3:]
        elif row.get("event") == "agent_changed":
            account["writes"] += 1
        self._tally_since_written(project, row)

    def _tally_since_written(self, project: str, row: Mapping[str, Any]) -> None:
        if row.get("event") == "agent_changed":
            if row.get("keep_method"):
                return
            self._since_written[project] = {"runs": 0, "last": None, "gained": None}
            return
        if "outcome" not in row:
            return
        since = self._since_written.setdefault(project, {"runs": 0, "last": None, "gained": None})
        prior = since["last"] or {}
        if row.get("work_record_id"):
            same_end = prior.get("work_record_id") and row.get("unchanged_failure") is True
        elif prior.get("work_record_id"):
            same_end = False
        else:
            keys = ("outcome", "reason", "stopped_at")
            same_end = prior and all(prior.get(key) == row.get(key) for key in keys)
        if same_end:
            since["same_ends"] = since.get("same_ends", 1) + 1
        else:
            since["same_ends"], since["first_same_end_at"] = 1, row.get("at")
        since["runs"] += 1
        since["last"] = dict(row)
        change = row.get("inventory_change")
        # Endpoints and inventory only. A survey, fight or build can still have achieved its purpose.
        pos = row.get("position")
        if (isinstance(change, Mapping) and not change and isinstance(pos, (list, tuple))
                and len(pos) == 3 and pos == row.get("start_position")
                and row.get("dimension") and row.get("start_dimension", row["dimension"]) == row["dimension"]):
            same = prior.get("position") == pos and prior.get("dimension") == row["dimension"]
            since["same_place_empty"] = 1 + (since.get("same_place_empty", 0) if same else 0)
        else:
            since.pop("same_place_empty", None)
        if isinstance(change, Mapping):
            gained = since["gained"] if since["gained"] is not None else {}
            for name, count in change.items():
                if isinstance(count, (int, float)) and count > 0:
                    gained[str(name)] = gained.get(str(name), 0) + int(count)
            since["gained"] = gained

    def runs_since_written(self, project_id: str) -> dict[str, Any]:
        """The runs of the current method, across note and priority edits: runs, the
        last end row, and the items those runs gained (None when no run said
        what changed)."""
        with self._lock:
            since = self._since_written.get(project_id)
            return copy.deepcopy(since) if since else {"runs": 0, "last": None, "gained": None}

    def _rows(self, project: str) -> list[dict[str, Any]]:
        """The last result and the run events after it, in log order."""
        results = self._results.get(project) or []
        return [*results[-1:], *self._events.get(project, ())]

    def _load_recent(self) -> None:
        try:
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("project"):
                self._remember(row)

    def _reconcile_restart(self) -> None:
        """A store opens once per session start: an item the log shows started
        and never ended was cut off by the restart, and waits again."""
        with self._lock:
            running = [project for project in self._events
                       if _run_state(self._rows(project), standing=False)[0] == "running"]
            for project in running:
                self._append({"at": _now(), "project": project, "event": "restart"})

    def _read(self) -> dict[str, Any]:
        # Only a missing file is an empty profile.  Any other read or parse
        # error raises, so no write can replace a profile it failed to read.
        try:
            with self._pending_lock:
                pending = self._pending
            text = pending if pending is not None else self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {"revision": 0, "profile": {}, "changes": []}
        except OSError as exc:
            raise LifeProfileUnreadable(f"cannot read life profile {self.path}: {exc}") from exc
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise LifeProfileUnreadable(f"life profile {self.path} is not valid JSON: {exc}") from exc
        if not isinstance(value, dict) or not isinstance(value.get("profile"), dict):
            raise LifeProfileUnreadable(f"life profile {self.path} has no profile object")
        try:
            record = {"revision": int(value.get("revision") or 0), "profile": value["profile"],
                      "changes": list(value.get("changes") or [])}
        except (TypeError, ValueError) as exc:
            raise LifeProfileUnreadable(f"life profile {self.path} has a bad revision or changes: {exc}") from exc
        if any(key in record["profile"] for key in LEGACY_SITE_FIELDS):
            self._migrate_sites(value, record)
        projects = record["profile"].get("projects")
        if isinstance(projects, list) and any(isinstance(item, Mapping) and old_form(item) for item in projects):
            record["profile"] = {**record["profile"], "projects": [_from_old_form(item) for item in projects]}
        return record

    def _migrate_sites(self, value: dict[str, Any], record: dict[str, Any]) -> None:
        """A profile written before the place record kept its home and outposts itself: they move to
        the world record's marks, and the profile file is written again without them, at its revision.
        A site that no longer passes the checks is left in the file, so nothing is lost unseen."""
        profile = record["profile"]
        for key in LEGACY_SITE_FIELDS:
            if key not in profile:
                continue
            written = profile.pop(key)
            try:
                self.world.mark_places(legacy_site_places({key: written}))
            except LifeProfileError:
                profile[f"{key}_not_carried_over"] = written
        self._write({**value, "profile": profile})

    @staticmethod
    def _check_revision(record: Mapping[str, Any], expected: int, project: str | None = None,
                        *, revoking: bool = False) -> None:
        current, expected = int(record["revision"]), int(expected)
        if expected == current:
            return
        # A program the Agent sent in the same response
        # only puts its own item on the ladder; a write the Agent read before
        # it changes nothing that item holds, so it is not stale.
        later = [row for row in record["changes"] if int(row.get("revision") or 0) > expected]
        if (0 <= expected < current and len(later) == current - expected
                and [row.get("revision") for row in later] == list(range(expected + 1, current + 1))
                and all((row.get("author") in (WORK_AUTHOR, FLOOR_AUTHOR) and (not project or row.get("project") != project))
                        or (revoking and not row.get("project") and row.get("fields") and "projects" not in row["fields"])
                        or (project and row.get("project") and row["project"] != project and not row.get("ordered"))
                        for row in later)):
            return
        raise LifeRevisionConflict(
            f"the profile is at revision {record['revision']}, not {expected}; read_life and retry")

    def _commit(self, record: Mapping[str, Any], profile: dict[str, Any], *, reason: str,
                author: str, wrote: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """wrote names what the write touched (fields, or the project), so a reader can tell when an entry was
        last written (provenance.written_at)."""
        reason = str(reason or "").strip()
        if not reason:
            raise LifeProfileError("say in one sentence why the profile changes")
        revision = int(record["revision"]) + 1
        changes = [*record["changes"], {"revision": revision, "at": _now(), "author": author,
                                        "reason": reason[:MAX_TEXT_CHARS], **(wrote or {})}][-KEPT_CHANGES:]
        value = {"revision": revision, "profile": profile, "changes": changes}
        self._write(value)
        return copy.deepcopy(value)

    def _write(self, value: Mapping[str, Any]) -> None:
        text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
        if len(text) > MAX_PROFILE_CHARS:
            raise LifeProfileError(
                f"serialized profile is {len(text)} characters; the limit is {MAX_PROFILE_CHARS}")
        with self._pending_lock:
            self._pending = text
            self._pending_revision = value["revision"]
        self._writer.write(self._write_file, text)

    def _write_file(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(text)
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        finally:
            with self._pending_lock:
                if self._pending is text:
                    self._pending = None


# -- shape checks ------------------------------------------------------------


def normalize_profile(profile: Mapping[str, Any], *, partial: bool = False) -> dict[str, Any]:
    """Check the shape of every known field; keep unknown seed fields out."""
    out: dict[str, Any] = {}
    if profile.get("mine") is not None:
        out["mine"] = _mine(profile["mine"])
    if profile.get("belongings") is not None:
        belongings = profile["belongings"]
        if not isinstance(belongings, list) or len(belongings) > MAX_BELONGINGS:
            raise LifeProfileError(f"belongings must be a list of at most {MAX_BELONGINGS}")
        out["belongings"] = [_belonging(item, f"belongings[{index}]") for index, item in enumerate(belongings)]
    for key in ("routine", "personality"):
        if profile.get(key) is not None:
            out[key] = _text(profile[key], key)
    if profile.get("relationships") is not None:
        relationships = profile["relationships"]
        if not isinstance(relationships, list) or len(relationships) > MAX_RELATIONSHIPS:
            raise LifeProfileError(f"relationships must be a list of at most {MAX_RELATIONSHIPS}")
        out["relationships"] = []
        for index, item in enumerate(relationships):
            if not isinstance(item, Mapping) or not str(item.get("player") or "").strip():
                raise LifeProfileError(f"relationships[{index}] needs a player name")
            row = {"player": _text(item["player"], f"relationships[{index}].player")}
            _optional_text(item, row, "note", f"relationships[{index}].note")
            out["relationships"].append(row)
    if profile.get("rules") is not None:
        out["rules"] = _rules(profile["rules"])
    if profile.get("stance") is not None:
        out["stance"] = _stance(profile["stance"])
    if profile.get("posture") is not None:
        out["posture"] = _posture(profile["posture"])
    if profile.get("stance_cleared_at") is not None and _stance_time(profile["stance_cleared_at"]) is not None:
        out["stance_cleared_at"] = profile["stance_cleared_at"]
    if profile.get("projects") is not None:
        projects = profile["projects"]
        if not isinstance(projects, list):
            raise LifeProfileError("projects must be a list")
        out["projects"] = [normalize_project(item, {**profile, **out}) for item in projects]
    return out


def normalize_project(project: Mapping[str, Any], profile: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(project, Mapping):
        raise LifeProfileError("a project must be an object")
    project_id = str(project.get("id") or "")
    if len(project_id) > 48:
        raise LifeProfileError(f"project.id is {len(project_id)} characters; the limit is 48")
    if not _PROJECT_ID.fullmatch(project_id):
        raise LifeProfileError("project id must be 1-48 lowercase letters, digits or '-'")
    out = {"id": project_id, "intent": _text(project.get("intent"), f"{project_id}.intent")}
    status = str(project.get("status") or "active")
    if status not in PROJECT_STATUSES:
        raise LifeProfileError(f"{project_id}.status must be one of {list(PROJECT_STATUSES)}")
    out["status"] = status
    # Maturity is what is written: id and intent (think), when or area (look),
    # program (walk).  why is for the Agent; when is read by Decision.
    for key in ("note", "why"):
        _optional_text(project, out, key, f"{project_id}.{key}", hint=_NOTE_HINT)
    _optional_text(project, out, "when", f"{project_id}.when")
    place = project.get("place")
    if place is not None and place != "":
        if not isinstance(place, str) or len(place.strip()) > MAX_PLACE_NAME_CHARS:
            raise LifeProfileError(f"{project_id}.place must be the name of one of your places, at most "
                                   f"{MAX_PLACE_NAME_CHARS} characters")
        out["place"] = place.strip()
    where = project.get("where")
    if where is not None and where != {}:
        # Kept as written, read or not: what the program cannot read is unknown (guards.py).
        out["where"] = json.loads(json.dumps(where))
    for mark in ("one_shot", "one_call", "require_where"):
        if isinstance(project.get(mark), bool):
            out[mark] = project[mark]
    if body_item(project):
        out["owner"] = BODY_OWNER
    standing = project.get("standing")
    if standing is not None:
        if not isinstance(standing, bool):
            raise LifeProfileError(f"{project_id}.standing must be true or false")
        if standing or project.get("measure"):
            out["standing"] = standing
    skills = project_skills(project, project_id)
    if skills:
        out["skills"] = skills
    if project.get("stance") is not None:
        out["stance"] = _item_stance(project["stance"], project_id)
    if project.get("rules") is not None:
        try:
            out["rules"] = _rules(project["rules"])
        except LifeProfileError as exc:
            raise LifeProfileError(f"{project_id}.{exc}") from None
    _need_fields(project, out, project_id)
    if project.get("area") is not None:
        areas = {area["name"] for area in (profile.get("mine") or {}).get("areas") or []
                 if isinstance(area, Mapping) and isinstance(area.get("name"), str)}
        area = str(project.get("area") or "")
        if area not in areas:
            raise LifeProfileError(
                f"{project_id}.area must name one of the profile's mine.areas {sorted(areas)}; "
                "mark the place as yours first with update_life")
        out["area"] = area
    program = project.get("program")
    if program is not None and program != {}:
        # A work tree an older save kept beside the program is dropped: the program is the how.
        out["program"] = _item_program(program, project_id)
        return out
    work = project.get("work")
    if (work is None and project.get("decision_calls") and out.get("measure") and not body_item(out)
            and any(r.get("call") and not any(k in r for k in ("valid_for", "for_s", "until"))
                    for r in out.get("rules", ()))):
        out["decision_calls"] = True
    if work is not None:
        # Written in the old work-tree form, which nothing runs any more. A floor item takes its template's
        # program; any other stays on the ladder as written, not offered until the Agent writes a program.
        program = _template_program(out)
        if program is not None:
            out["program"] = program
        else:
            out["work"] = json.loads(json.dumps(work))
    return out


def _template_program(project: Mapping[str, Any]) -> dict[str, Any] | None:
    """The program of the Skill template an item is put on from, found by the item's id among the ladder
    items of the Skills mounted on it. None for an item that is not the Body's, or whose id no template has."""
    if not body_item(project):
        return None
    for ref in [f"{skill}/{project['id']}" for skill in project.get("skills") or ()]:
        try:
            template = project_from_template({"id": project["id"], "template": ref})
        except LifeProfileError:
            continue
        if isinstance(template.get("program"), Mapping):
            return _item_program(template["program"], str(project["id"]))
    return None


def _item_program(program: Any, project_id: str) -> dict[str, Any]:
    """An item's how as a program (body_program): the code the reflex layer runs when it chooses the item,
    and its time. Its lines are checked against the Body's functions when it is written (check_write)."""
    from minebot.app import body_program

    if not isinstance(program, Mapping) or set(program) - {"code", "timeout_s"}:
        raise LifeProfileError(f'{project_id}.program is {{"code": "...", "timeout_s": seconds}}')
    code = program.get("code")
    if not isinstance(code, str) or not code.strip() or len(code) > body_program.MAX_CODE_CHARS:
        raise LifeProfileError(f"{project_id}.program.code must be a program of 1 to "
                               f"{body_program.MAX_CODE_CHARS} characters")
    out: dict[str, Any] = {"code": code}
    timeout_s = program.get("timeout_s")
    if timeout_s is not None:
        if not _number(timeout_s) or not 0 < timeout_s <= body_program.MAX_TIMEOUT_S:
            raise LifeProfileError(f"{project_id}.program.timeout_s must be 1 to {body_program.MAX_TIMEOUT_S:g} s")
        out["timeout_s"] = timeout_s
    return out


def has_ways(project: Mapping[str, Any]) -> bool:
    """A runnable method or explicitly delegated calls for a measured project."""
    return isinstance(project.get("program"), Mapping) or project.get("decision_calls") is True


def old_form(project: Mapping[str, Any]) -> bool:
    """The item's how was written as a work tree, the form before programs, and it has no program."""
    return "work" in project and not has_ways(project)


def _from_old_form(project: Any) -> Any:
    """An item of a save made before programs, as it is read: a floor item whose id is a template's takes
    that template's program in place of its tree and keeps the Agent's other fields; any other item is
    read as written (old_form: kept on the ladder, not offered)."""
    if not isinstance(project, Mapping) or not old_form(project) or not isinstance(project.get("id"), str):
        return project
    program = _template_program(project)
    if program is None:
        return project
    return {**{key: value for key, value in project.items() if key != "work"}, "program": program}


_BUILTIN_SKILLS: Any = None


def _need_fields(project: Mapping[str, Any], out: dict[str, Any], project_id: str) -> None:
    """A need's own fields beside the item's, each optional and
    the Agent's: measure, what the program counts and the target; pace, the progress
    the Agent expects. serves is the program's, on an item made from one of the
    Agent's calls: the need that call was for. Checked for shape only."""
    measure = project.get("measure")
    if measure is not None and measure != {}:
        out["measure"] = check_measure(measure, project_id)
    pace = project.get("pace")
    if pace is not None and pace != {}:
        if (not isinstance(pace, Mapping) or set(pace) != {"gap_down_by", "within_s"}
                or not all(_number(pace[key]) and pace[key] > 0 for key in pace)):
            raise LifeProfileError(f"{project_id}.pace is {{\"gap_down_by\": n, \"within_s\": seconds}}, both "
                                   "positive: how much of the gap you expect to close in that time")
        out["pace"] = {"gap_down_by": pace["gap_down_by"], "within_s": pace["within_s"]}
    serves = project.get("serves")
    if serves is not None:
        if not isinstance(serves, str) or not _PROJECT_ID.fullmatch(serves):
            raise LifeProfileError(f"{project_id}.serves must name a need id")
        out["serves"] = serves


def bind_measure_site(measure: Any, dimension: str | None) -> Any:
    """Bind newly authored coordinates to the view that supplied them. Leave old saves alone."""
    if (isinstance(measure, Mapping) and measure.get("box") is not None
            and measure.get("dimension") is None and dimension):
        return {**measure, "dimension": dimension}
    return measure


def check_measure(measure: Any, project_id: str = "") -> dict[str, Any]:
    """A need's measure, checked for shape: {"count": an item id, one of
    guards.CATEGORIES, or one of MEASURED_FACTS; "target": n; "include_stored": true to
    count what remembered containers hold too (items only)}, or with "box": two corners
    [x, y, z] to count the blocks of that kind standing in the box instead (at most
    MEASURE_BOX_MAX_CELLS cells), and "dimension" the box is in (read where the Body is
    when none is named). The gap is how many the count is short of the target."""
    name = f"{project_id}.measure" if project_id else "measure"
    if isinstance(measure, Mapping) and "holds" in measure:
        # A done test that is a state of the world, not a count carried: a bed placed, a dimension reached.
        # The same predicates as where, read on every frame; unknown leaves the need open.
        if set(measure) != {"holds"} or not isinstance(measure["holds"], Mapping):
            raise LifeProfileError(f"{name} with holds is {{\"holds\": a where predicate}} and nothing beside it")
        problems = guards.check(measure["holds"], f"{name}.holds")
        if problems:
            raise LifeProfileError("; ".join(problems))
        return {"holds": json.loads(json.dumps(measure["holds"]))}
    shape = (f"{name} is {{\"count\": an item id (or {', '.join(guards.CATEGORIES)}) or one of "
             f"{', '.join(MEASURED_FACTS)}, \"target\": n, \"include_stored\": true to count remembered "
             "containers too, or \"box\": [[x, y, z], [x, y, z]] to count those blocks standing in the box, "
             "with \"dimension\" the box is in}, or {\"holds\": a where predicate} for a state of the world")
    if not isinstance(measure, Mapping) or set(measure) - {"count", "target", "include_stored", "box", "dimension", "properties"}:
        raise LifeProfileError(shape)
    count, target = measure.get("count"), measure.get("target")
    if not isinstance(count, str) or not _ITEM_PATTERN.fullmatch(count.removeprefix("minecraft:")):
        raise LifeProfileError(shape)
    normalized_count = game_item_name(count.strip().lower())
    plain_count = normalized_count.removeprefix("minecraft:")
    # What a measure can count: a fact the Body reports, an item id, one of the categories the condition language
    # counts (guards.CATEGORIES: cooked_meat is every cooked meat held), or, in a box, a block of that name. Any
    # other name would read 0 for ever, which says "none held" of a thing that does not exist.
    is_box_measure = measure.get("box") is not None
    if (plain_count not in MEASURED_FACTS and not is_item(normalized_count)
            and plain_count not in guards.CATEGORIES and not is_box_measure):
        suggestions = near_items(count)
        hint = ", ".join(suggestions) if suggestions else "none"
        raise LifeProfileError(f"{name}: {count} is not an item id; nearby item ids: {hint}")
    if not _number(target) or target < 0:
        raise LifeProfileError(f"{name}.target must be a number of at least 0")
    out: dict[str, Any] = {"count": plain_count, "target": target}
    stored = measure.get("include_stored")
    if stored is not None:
        if not isinstance(stored, bool):
            raise LifeProfileError(f"{name}.include_stored must be true or false")
        if stored and out["count"] in MEASURED_FACTS:
            raise LifeProfileError(f"{name}.include_stored counts items; {out['count']} is read as the Body says it")
        if stored:
            out["include_stored"] = True
    if measure.get("box") is not None:
        if out["count"] in MEASURED_FACTS or out.get("include_stored"):
            raise LifeProfileError(f"{name}.box counts blocks standing in the world, not {out['count']} or what "
                                   "containers hold")
        out["box"] = _check_box(measure["box"], f"{name}.box")
    if "properties" in measure:
        props = measure["properties"]
        if ("box" not in out or not isinstance(props, Mapping) or not props
                or not all(isinstance(k, str) and _ITEM_PATTERN.fullmatch(k)
                           and type(v) in (str, int, bool) and _ITEM_PATTERN.fullmatch(str(v).lower())
                           for k, v in props.items())):
            raise LifeProfileError(f"{name}.properties needs a box and block state pairs such as lit=true")
        out["properties"] = {k: str(v).lower() for k, v in props.items()}
    if measure.get("dimension") is not None:
        if "box" not in out:
            raise LifeProfileError(f"{name}.dimension names the dimension of its box; it has no box")
        if not isinstance(measure["dimension"], str) or dimension_id(measure["dimension"]) is None:
            raise LifeProfileError(f"{name}.dimension must name a dimension, such as overworld")
        out["dimension"] = dimension_id(measure["dimension"])
    return out


def _check_box(box: Any, name: str) -> list[list[int]]:
    """Two corners [x, y, z] of whole numbers, as the lowest and the highest corner."""
    if (not isinstance(box, (list, tuple)) or len(box) != 2
            or not all(isinstance(corner, (list, tuple)) and len(corner) == 3
                       and all(type(part) is int for part in corner) for corner in box)):
        raise LifeProfileError(f"{name} must be two corners [x, y, z] of whole block numbers")
    low = [min(box[0][axis], box[1][axis]) for axis in range(3)]
    high = [max(box[0][axis], box[1][axis]) for axis in range(3)]
    cells = math.prod(high[axis] - low[axis] + 1 for axis in range(3))
    if cells > MEASURE_BOX_MAX_CELLS:
        raise LifeProfileError(f"{name} holds {cells} cells; a measured box holds at most {MEASURE_BOX_MAX_CELLS}")
    return [low, high]


def project_from_template(project: Mapping[str, Any], _through: tuple[str, ...] = ()) -> dict[str, Any]:
    """An item written as ``template`` "<skill>/<id>": that Skill's ladder item, with the given fields over it.

    The Skill is mounted on the item when there is room, so its text is in
    effect while the item runs. Without ``template`` the item is as given. A Skill's
    item that names a template itself (a ledger's need over another Skill's
    ways) is read through it first, and both Skills are mounted.
    """
    ref = project.get("template")
    if ref is None:
        return dict(project)
    if not isinstance(ref, str) or ref.count("/") != 1:
        raise LifeProfileError("template is '<skill>/<item id>', such as 'hostile-survival/tunnel'")
    from minebot.app.skills import SkillCatalog, SkillSettings, skill_ladder_items

    settings = SkillSettings.from_env()
    if not settings.templates:
        raise LifeProfileError("Skill templates are disabled for this session")
    global _BUILTIN_SKILLS
    if _BUILTIN_SKILLS is None:
        _BUILTIN_SKILLS = SkillCatalog(settings=settings)
    skill, item_id = (part.strip() for part in ref.split("/"))
    document = _BUILTIN_SKILLS.load(skill)
    if document is None:
        raise LifeProfileError(f"template {ref!r}: no Skill is named {skill!r}")
    items = skill_ladder_items(document.body)
    if item_id not in items:
        raise LifeProfileError(f"template {ref!r}: Skill {skill} writes no ladder item {item_id!r}; "
                               f"its ladder items are {sorted(items) or 'none'}")
    template = copy.deepcopy(items[item_id])
    if template.get("template") is not None:
        if ref in _through:
            raise LifeProfileError(f"template {ref!r} leads back to itself through {' -> '.join(_through)}")
        template = project_from_template(template, (*_through, ref))
    given = {key: value for key, value in project.items() if key != "template" and value is not None}
    if "when" in given and "where" not in given and given["when"] != template.get("when"):
        # The Skill's where says its own when; it may not say the one given here.
        template.pop("where", None)
    merged = {**template, **given}
    skills = list(merged.get("skills") or [])
    if skill not in skills and len(skills) < MAX_MOUNTED_SKILLS:
        skills.append(skill)
    if skills:
        merged["skills"] = skills
    return merged


def project_skills(project: Mapping[str, Any], project_id: str = "") -> list[str]:
    """The item's mounted Skill names, checked for shape only; [] or absent means none."""
    value = project.get("skills")
    if value is None:
        return []
    name = f"{project_id or project.get('id')}.skills"
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise LifeProfileError(f"{name} must be a list of Skill names")
    clean = [item.strip() for item in value]
    for item in clean:
        if len(item) > MAX_SKILL_NAME_CHARS or not SKILL_NAME_PATTERN.fullmatch(item):
            raise LifeProfileError(f"{name}: {item!r} is not a Skill name (lowercase words joined by '-')")
    if len(set(clean)) != len(clean):
        raise LifeProfileError(f"{name} names a Skill twice")
    if len(clean) > MAX_MOUNTED_SKILLS:
        raise SkillMountError("skill_mount_count_exceeded",
                              f"{name} has {len(clean)} Skills; at most {MAX_MOUNTED_SKILLS} Skills may be mounted")
    return clean


def mounted_skill_names(projects: Iterable[Mapping[str, Any]],
                        dimension: str | None = "overworld") -> list[tuple[str, str]]:
    """(name, first item holding it) over the given items, in ladder order,
    with the Body in this dimension ("overworld", "nether" or "end"; None: in
    any). An item whose wheres hold only in other dimensions mounts nothing
    here: its Skills are mounted once the Body is in one of its dimensions, so
    the End's items take no room in the prompt in the Overworld."""
    held: dict[str, str] = {}
    for item in projects:
        if not isinstance(item, Mapping):
            continue
        if dimension is not None and dimension not in guards.item_dimensions(item):
            continue
        for name in item.get("skills") or ():
            held.setdefault(str(name), str(item.get("id")))
    return list(held.items())


# The caps on what is mounted at once (skill_mounts.skill_mount_check).
_MOUNT_CAPS = ("skill_mount_count_exceeded", "skill_mount_chars_exceeded")


# Stop reasons of an end the Agent itself made (reflex_question.AGENT_ENDED_REASONS).
_AGENT_ENDED = ("reflex_cancel", "taken_over_by_agent_call")
# Those of them where the Agent took the Body, not the item.
_TOOK_THE_BODY = ("taken_over_by_agent_call",)


def call_item(project: Mapping[str, Any]) -> bool:
    """An item made from one Body call of the Agent's (put_delegated one_call): a step of a need, or of
    now, not a need of its own."""
    return project.get("one_call") is True


def _open_needs(projects: Iterable[Any]) -> int:
    """The Agent's own active needs on a ladder (MAX_OPEN_NEEDS): its items and the plans it delegated,
    not the Body's own items nor the items made from one of its calls."""
    return sum(1 for item in projects if isinstance(item, Mapping) and item.get("status", "active") == "active"
               and not body_item(item) and not call_item(item))


def _check_open_needs(projects: list[Any], before: Iterable[Any]) -> None:
    """A write that would open more than MAX_OPEN_NEEDS of the Agent's needs is refused."""
    count = _open_needs(projects)
    if count > MAX_OPEN_NEEDS and count > _open_needs(before):
        raise LifeProfileError(
            f"at most {MAX_OPEN_NEEDS} of your needs are open at once, the plans you delegate among them; retire "
            "one, mark one paused, or fold this one into another")


def batch_item(project: Mapping[str, Any]) -> bool:
    """Explicit one-batch acquisition. Old measured projects maintain stock by default."""
    return project.get("standing") is False and isinstance(project.get("measure"), Mapping)


def standing_item(project: Mapping[str, Any]) -> bool:
    """An item that stays on the ladder after a run completes: written standing,
    or a need with a measure, which closes and opens again by its gap."""
    return bool(project.get("standing", isinstance(project.get("measure"), Mapping)))


def _end_state(row: Mapping[str, Any], *, standing: bool, body: bool = False) -> str:
    """The run state one end row leaves the item in (PROJECT_RUN_STATES). The
    Agent's items and the Body's end alike: a stall, a block or a hand-back
    is a fact on the need, and it comes back as the frames say.

    A run the Agent ended (it cancelled or paused the run, took the Body, or its
    own call took over) leaves the item waiting for its word. Taking the Body
    is the exception for the Body's own item (body): the Agent took the Body,
    not the need, and while it holds the Body the Body's own items go on; the
    item is offered again like a yielded one."""
    outcome = row.get("outcome")
    reason = str(row.get("reason") or "")
    if row.get("invalid_program") is True:
        return "invalid_program"
    if outcome == "completed":
        return "offerable" if standing else "completed"
    if outcome == "not_completed" and row.get("execution_result") == "completed" and not row.get("local_failure"):
        return "offerable"
    if outcome == "ran_unproven":
        # Every step ran and nothing written on the item could show it done: it stays open, by its when.
        return "offerable"
    if outcome == "yielded" or (outcome == "cancelled" and reason.startswith("generation_invalidated:session_command")):
        # Yielded, or ended because the session itself went away (a quit
        # before a restart): not the item's fault, it is offerable again like
        # after a restart row.
        return "offerable"
    if outcome == "paused" or any(word in reason for word in _AGENT_ENDED):
        return "offerable" if body and any(word in reason for word in _TOOK_THE_BODY) else "stopped_by_agent"
    if isinstance(row.get("stalled"), Mapping):
        return "stalled"
    if outcome == "put_down":
        return "put_down"
    return "failed"


def _run_state(rows: Iterable[Mapping[str, Any]], *, standing: bool, body: bool = False) -> tuple[str, str | None]:
    """An Agent change does not stop a running item; between runs it
    makes the item offerable again, whatever its last run ended as."""
    state, since = "offerable", None
    for row in rows:
        event, before = row.get("event"), state
        if event == "agent_changed" and state == "running":
            continue
        if "outcome" in row:
            state = _end_state(row, standing=standing, body=body)
        elif event == "started":
            state = "running"
        elif event in ("restart", "agent_changed"):
            state = "offerable"
        if state != before or since is None or "outcome" in row:
            since = row.get("at")
    return state, since


_STOP_WORDS = frozenset("the and for with from into onto then than that this when while until once over under "
                        "get got make made put use have has its it's your you any all one two near back out off "
                        "keep stay go take least more inventory items item block blocks body near kind every "
                        "then".split())
# Ids that say nothing about the intent: work-1 and work-2 are not the same item.
_GENERIC_STEMS = frozenset({"work", "item", "task", "step", "project", "goal", "plan", "job"})


def _intent_words(text: Any) -> set[str]:
    return {word for word in re.findall(r"[a-z]{3,}", str(text or "").lower()) if word not in _STOP_WORDS}


def _id_stem(project_id: str) -> str:
    """dawn-out-38 -> dawn-out; an id with no number is its own stem only when it has one."""
    stem = re.sub(r"(?:-?\d+)+$", "", project_id)
    return stem if stem != project_id and len(stem) >= 3 and stem not in _GENERIC_STEMS else ""


def _end_cause(end: Mapping[str, Any]) -> tuple[Any, str] | None:
    """What one run ended on, for the word-for-word "same step, same reason" check."""
    if end.get("outcome") in ("completed", "not_completed", "ran_unproven"):
        return None
    step = end.get("step") if isinstance(end.get("step"), Mapping) else None
    if step is not None:
        cause = step.get("result") or step.get("why")
        return (step.get("node"), str(cause)) if cause else None
    return (None, str(end["reason"])) if end.get("reason") else None


def one_shot(project: Mapping[str, Any]) -> bool:
    """An item the runtime made from one program of the Agent's when it took the
    Body (work-<n>).  Its one
    run is the whole of it.  put_delegated marks it one_shot; an item stored
    before the mark is known by its id, and the Agent's own write of such an
    id makes it the Agent's item."""
    marked = project.get("one_shot")
    if isinstance(marked, bool):
        return marked
    return bool(_GENERATED_ID.fullmatch(str(project.get("id") or "")))


def _ran(rows: Iterable[Mapping[str, Any]]) -> bool:
    """Whether the item has run since it was last written: a run ended, or a
    restart cut one off.  A run the Agent ended itself (paused, cancelled or
    took the Body from: it may resume it) or whose Body an Agent's call took
    (yielded: it waits again) has not ended."""
    ran = started = False
    for row in rows:
        event = row.get("event")
        if event == "agent_changed":
            ran = started = False
        elif event == "started":
            started = True
        elif event == "restart":
            ran = ran or started
        elif "outcome" in row:
            ran = row.get("outcome") != "yielded" and _end_state(row, standing=False) != "stopped_by_agent"
            started = False
    return ran


def off_ladder(project: Mapping[str, Any], state: Mapping[str, Any]) -> str | None:
    """Why a finished item leaves the ladder, or None while it is still live.

    The Agent marked it done, a one-shot item's last run completed with
    every step judged done, or an item made from one call of the Agent's
    ran (one_shot).  An item that completed past a reported step stays
    until the Agent has seen it.
    """
    if project.get("status") == "done":
        return "done_by_you"
    if state.get("state") == "ran_once":
        return "ran_once"
    if standing_item(project) or state.get("state") != "completed":
        return None
    if batch_item(project):
        return "completed"
    last = state.get("last_result") if isinstance(state.get("last_result"), Mapping) else {}
    return None if last.get("reported_steps") else "completed"


def life_summary(record: Mapping[str, Any]) -> dict[str, Any]:
    """What the Agent sees each turn: where it lives and how.

    The plan ladder is not repeated here: LADDER is the one place that
    lists its items, in the Body's own words.
    """
    profile = record.get("profile") or {}
    summary: dict[str, Any] = {"revision": record.get("revision", 0)}
    # The posture still applies before the first write and after the last override is removed.
    summary["posture"] = dict(posture_module.current(profile))
    if not profile:
        summary["note"] = ("You have no life profile in this world yet. Write one with update_life: "
                           "a home at coordinates you have read, a routine, how you treat players.")
        return summary
    # The home and camps are in PLACES, with the rest of the places.
    for key in ("routine", "rules", "stance", "personality", "relationships"):
        if key in profile:
            summary[key] = profile[key]
    if profile.get("mine"):
        summary["mine_areas"] = [area["name"] for area in profile["mine"].get("areas") or []]
    return summary


# -- Agent tools -------------------------------------------------------------

_LIFE_TEXT_RULE = (
    "Write everything in English. Use coordinates you have actually read, with the dimension. "
    "Follow or stand-by is not a switch: say it in a routine or relationship sentence; the reflex "
    "layer reads those sentences every second while you are not driving the Body."
)


def register_life_tools(registry: Any, store: LifeStore, *,
                        project_activity: Callable[[], Mapping[str, Any]] | None = None,
                        skill_check: Callable[[list[str], list[str]], None] | None = None,
                        dimension_now: Callable[[], str | None] | None = None,
                        dimension_seen: Callable[[], str | None] | None = None,
                        stance_facts: Callable[[], Mapping[str, Any] | None] | None = None,
                        stance_arrived: Callable[[Mapping[str, Any]], str | None] | None = None,
                        memories: Callable[[], list[Mapping[str, Any]]] | None = None,
                        stop_run: Callable[[str], None] | None = None,
                        replace_paused: Callable[[str], None] | None = None,
                        emit: Callable[..., Any] | None = None) -> None:
    """``read_life`` / ``update_life`` / ``update_life_project``; none moves the Body, but an item the
    Agent pauses, marks done or removes stops the run of it that goes on (``stop_run``).

    ``skill_check(written, mounted)`` raises ``SkillMountError`` when a Skill
    the write names cannot be mounted or the mounted set after the write
    breaks a cap; without it a write that names Skills is rejected.
    """
    from minebot.brain.registry import RegisteredTool, ToolSidecar
    from minebot.contract import ToolResult

    def sidecar(name: str, permission: str, tool_type: str) -> Any:
        return ToolSidecar(name, mutating=False, source="agent.life", tool_type=tool_type,
                           permission=permission, body_scope=(), terminal_truth=("LifeProfile.revision",),
                           agent=True)

    def shown(_reason: str, metrics: dict[str, object]) -> dict[str, object]:
        return dict(metrics)

    def shown_write(_reason: str, metrics: dict[str, object]) -> dict[str, object]:
        """What a write tells the Agent: what it changed, not the whole profile again.

        CURRENT_CONTEXT shows the life and the ladder as they stand with every
        request, and read_life returns the whole profile. Echoed after each
        write, the profile entered the conversation once per write and stayed
        in every request after it.
        """
        visible = {key: value for key, value in metrics.items() if key not in {"profile", "projects"}}
        # A template is already available via the mounted Skill and read_life.
        if visible.get("template") and isinstance(visible.get("project"), Mapping):
            visible["project"] = {k: v for k, v in visible["project"].items() if k != "program"}
        return visible

    def read(_params: dict[str, object]) -> Any:
        if _params.get("view") == "places":
            # Every place in full, as PLACES lists them one line each.
            from minebot.app.home_view import place_index

            snapshot = store.world.snapshot()
            return ToolResult(True, "life_places", False, metrics={"places": place_index(
                snapshot, memories=memories() if memories is not None else ()), "routes": snapshot.get("routes") or []})
        if _params.get("need_id") is not None or _params.get("since_seq") is not None:
            # A slice of the event log: one need's events after a sequence number.
            since = _params.get("since_seq")
            limit = _params.get("limit")
            events = store.need_events.since(
                int(since) if isinstance(since, int) and not isinstance(since, bool) else 0,
                need_id=None if _params.get("need_id") is None else str(_params["need_id"]),
                limit=int(limit) if isinstance(limit, int) and not isinstance(limit, bool) else NEED_EVENTS_SHOWN)
            return ToolResult(True, "need_events", False, metrics={
                "events": events, "last_seq": store.need_events.last_seq})
        try:
            record = store.read()
        except LifeProfileUnreadable as exc:
            return ToolResult(False, "life_profile_unreadable", True, metrics={"error": str(exc)})
        profile = dict(record["profile"])
        from minebot.app.ledger import attempt_state

        live, just_finished, states = [], [], {}
        actors = project_activity() if project_activity else None
        for item in profile.get("projects") or []:
            state = states[item.get("id")] = store.project_state(item)
            if actors is not None:
                key = str(item.get("id"))
                state["state"], _ = attempt_state(state["state"], actors.get(key),
                                                  store.need_marks(key).get("method_revision"))
            if "off_ladder" not in state:
                live.append(item)
                continue
            # Off the ladder at once; the profile drops it with the next
            # write, and the log keeps it.
            row = {"id": item.get("id"), "intent": item.get("intent"), "why": state["off_ladder"],
                   "at": state.get("since"), "account": store.project_account(str(item.get("id")))}
            if "last_result" in state:
                row["last_result"] = state["last_result"]
            just_finished.append(row)
        if "projects" in profile:
            profile["projects"] = live
        return ToolResult(True, "life_read", False, metrics={
            "revision": record["revision"], "profile": profile,
            "recent_changes": record["changes"][-5:],
            # The Body's own record of each ladder item: waiting, running,
            # offerable, running, stalled, completed, failed, put_down,
            # stopped_by_agent (PROJECT_RUN_STATES).
            "project_states": {item["id"]: states[item["id"]]["state"] for item in live if item.get("id")},
            "project_results": {item["id"]: store.project_results(item["id"]) for item in live if item.get("id")},
            # Each item's whole account: runs, time, how they ended, rewrites.
            "project_accounts": {item["id"]: store.project_account(item["id"]) for item in live if item.get("id")},
            # Newest first; writing one's id again brings it back with its history.
            "finished_items": [*just_finished, *store.finished_items()][:SHOWN_FINISHED],
        })

    def rejected(reason: str, exc: Exception, *, project_id: object = None) -> Any:
        if isinstance(exc, LifeProfileUnreadable):
            return ToolResult(False, "life_profile_unreadable", True, metrics={"error": str(exc)})
        record = store.read()
        metrics = {"error": str(exc), "revision": record["revision"]}
        if isinstance(exc, LifeRevisionConflict) and project_id:
            # Project just the live order and the target from the same revision, never replay the write.
            live = [p for p in record["profile"].get("projects") or [] if "off_ladder" not in store.project_state(p)]
            held = next((p for p in live if p["id"] == project_id), None)
            metrics.update(ladder=[p["id"] for p in live], current_project=None)
            if held:
                metrics["current_project"] = {
                    **{k: held[k] for k in ("id", "status", "intent", "measure") if k in held},
                    "has_program": bool(held.get("program"))}
            metrics["error"] = ("Revision changed. No edit made. Check the returned ladder and target "
                                f"(null if absent). Retry only if still intended with expected_revision={record['revision']}.")
        return ToolResult(False, reason, True, metrics=metrics)

    def write_arguments(params, field):
        # Accept one explanation beside the change or inside it. Never silently choose between two.
        payload = params.get(field)
        if not isinstance(payload, dict):
            raise LifeProfileError(f"{field} must be an object")
        payload = dict(payload)
        inner = payload.pop("reason", None)
        outer = params.get("reason")
        if inner and outer and inner != outer:
            raise LifeProfileError(f"Conflicting reason and {field}.reason. Send just one.")
        return payload, str(outer or inner or "").strip()

    def short_note(row, name, notices):
        text = row.get("note") if isinstance(row, dict) else None
        if not isinstance(text, str) or len(text) <= MAX_TEXT_CHARS:
            return row
        notices.append(f"{name}.note kept {MAX_TEXT_CHARS} of {len(text)} characters.")
        return {**row, "note": text[:MAX_TEXT_CHARS]}

    def update(params: dict[str, object]) -> Any:
        notices = []
        try:
            changes, explanation = write_arguments(params, "changes")
            if changes.get("rules") is not None:
                check_rule_calls(_rules(changes["rules"]), registry)
            # A coordinate without a world came from this request. A portal
            # crossing during inference must not move the mark to the far side.
            sites = changes.get(PLACES_FIELD)
            if isinstance(sites, list):
                changes[PLACES_FIELD] = sites = [
                    short_note(site, f"places[{i}]", notices) for i, site in enumerate(sites)]
                source = dimension_seen or dimension_now
                if source and (dimension := source()):
                    changes = {**changes, PLACES_FIELD: [
                        {**site, "dimension": dimension}
                        if isinstance(site, Mapping) and isinstance(site.get("at"), (list, tuple))
                        and "dimension" not in site else site for site in sites]}
            seen = stance_facts() if stance_facts is not None and changes.get(STANCE_WHERE) else None
            record = store.update(changes, expected_revision=int(params.get("expected_revision") or 0),
                                  reason=explanation or "Updated " + ", ".join(changes), stance_facts=seen)
        except (LifeProfileError, LifeProfileUnreadable, TypeError, ValueError) as exc:
            return rejected("life_update_rejected", exc)
        metrics = {
            "revision": record["revision"], "profile": record["profile"],
            # The written fields as the profile now holds them.
            "changed": {key: (record["profile"].get("stance") or {}).get("ends_where") if key == STANCE_WHERE
                        else record.get("places_written") if key == PLACES_FIELD
                        else record["profile"].get(key) for key in changes}}
        if record.get("where_notes"):
            metrics["where_notes"] = record["where_notes"]
        if changes.get("stance") and stance_arrived and (notice := stance_arrived(record["profile"]["stance"])):
            metrics["while_planning"] = notice
        if notices:
            metrics["note_limits"] = notices
        return ToolResult(True, "life_updated", False, metrics=metrics)

    def check_write(project: Mapping[str, Any], profile: Mapping[str, Any]) -> None:
        if isinstance(project.get("program"), Mapping):
            from minebot.app import body_program

            parsed = body_program.parse_program(project["program"]["code"], body_program.program_functions(registry))
            if isinstance(parsed, body_program.ProgramSyntaxError):
                raise LifeProfileError(f"{project['id']}.program line {parsed.line}: {parsed.message}")

    def check_ladder(projects: list[dict[str, Any]], written: Mapping[str, Any] | None,
                     left_off: list[dict[str, str]] | None = None) -> None:
        names = list((written or {}).get("skills") or [])
        if not names and not any(item.get("skills") for item in projects):
            return
        if written is None:
            # A removal or a move mounts nothing new. Refused because the items
            # left still passed a cap, the Agent could not take off the
            # ladder the very item that held the slot it needed.
            return
        if skill_check is None:
            if names:
                raise SkillMountError("skill_not_found", "this runtime has no Skill catalog to mount from")
            return
        try:
            # The caps hold in each dimension: what is mounted there at once.
            for dimension in guards.DIMENSIONS:
                skill_check(names, [name for name, _item in mounted_skill_names(projects, dimension)])
        except SkillMountError as exc:
            if exc.code not in _MOUNT_CAPS or left_off is None or not isinstance(written, dict):
                raise
            fit_skills(projects, written, names, left_off)

    def fit_skills(projects: list[dict[str, Any]], written: dict[str, Any], names: list[str],
                   left_off: list[dict[str, str]]) -> None:
        """The caps bound the prompt's size; they do not refuse the Agent's
        write of its own item. The item keeps the Skills that fit, in the
        order it names them, and each one left off is said with why."""
        kept: list[str] = []
        for name in names:
            written["skills"] = [*kept, name]
            try:
                for dimension in guards.DIMENSIONS:
                    skill_check([name], [held for held, _item in mounted_skill_names(projects, dimension)])
            except SkillMountError as exc:
                if exc.code not in _MOUNT_CAPS:
                    raise
                why = str(exc).replace("this write would mount", "with it the ladder would mount")
                left_off.append({"skill": name, "why": why.replace(" Remove one from an item first.", "")})
                continue
            kept.append(name)
        if kept:
            written["skills"] = kept
        else:
            written.pop("skills", None)

    def update_project(params: dict[str, object]) -> Any:
        project_id = (params.get("project") or {}).get("id") if isinstance(params.get("project"), dict) else None
        left_off: list[dict[str, str]] = []
        try:
            notices = []
            project, explanation = write_arguments(params, "project")
            project = short_note(project, str(project_id), notices)
            operation = params.get("operation")
            live_edit = False
            if "operation" not in params:
                # An id alone can also refer to an archived method. A complete new
                # proposal names its own intent and method, so no old one is inferred.
                live_edit = not (project.get("intent") and (project.get("program") or project.get("template")))
                operation = "upsert"
            if (operation == "upsert" and project.get("template") is not None
                    and not str(project.get("when") or "").strip()):
                raise LifeProfileError("A template supplies the program. Write when this item fits in project.when.")
            template = project.get("template") if project.get("program") is None else None
            project = project_from_template(project)
            source = dimension_seen or dimension_now
            if "measure" in project and source:
                project["measure"] = bind_measure_site(project["measure"], source())
            if project.get("rules") is not None:
                check_rule_calls(_rules(project["rules"]), registry)
            like = (store.earlier_like(str(project.get("id") or ""), project.get("intent"))
                    if operation == "upsert" else [])
            record = store.update_project(
                str(operation or ""), project, live_edit=live_edit,
                expected_revision=int(params.get("expected_revision") or 0),
                reason=explanation or ("" if operation == "retire" else
                                       str(project.get("why") or f"{operation} {project_id}")),
                check_write=check_write, initial_why=explanation,
                before=None if params.get("before") is None else str(params["before"]),
                check_ladder=lambda projects, written: check_ladder(projects, written, left_off))
        except LifeProfileUnreadable as exc:
            return rejected("life_project_rejected", exc)
        except (SkillMountError, LifeProfileError, TypeError, ValueError) as exc:
            result = rejected(exc.code if isinstance(exc, SkillMountError) else "life_project_rejected", exc,
                              project_id=project_id)
            result.metrics["unchanged_project"] = str(project_id or "project")[:48]
            return result
        metrics: dict[str, Any] = {
            "revision": record["revision"], "projects": record["profile"].get("projects") or []}
        # The ladder's order after the write, and the written item as it is held.
        metrics["ladder"] = [item.get("id") for item in metrics["projects"]]
        held = next((item for item in metrics["projects"] if item.get("id") == project.get("id")), None)
        if held is not None:
            metrics["project"] = dict(held)
            if template and operation == "upsert":
                metrics["template"] = template
            if body_item(held) and held.get("status") == "paused":
                metrics["pause_note"] = (
                    "This is one of the Body's own items: it is held until the next dawn or dusk and then comes "
                    "back by itself. To change when it runs, rewrite its when, or put your own item before it.")
        written = str(project.get("id") or "")
        if emit is not None and written:
            # Only a write that took: the review trigger counts rewrites of one item from this.
            try:
                emit("life_project_written", project=written, operation=operation,
                     revision=record["revision"], status=None if held is None else held.get("status"))
            except Exception:
                pass
        if stop_run is not None and written and (held is None or held.get("status") in ("paused", "done")):
            # The Agent's word on the item: a run of it that goes on stops now.
            stop_run(written)
        elif replace_paused is not None and written and project.get("program") is not None:
            replace_paused(written)
        if record.get("left_ladder"):
            # Off the ladder with this write, kept in the log: writing an id again brings it back.
            metrics["left_ladder"] = record["left_ladder"]
        if record.get("where_notes"):
            # The item is written; these parts of its conditions are read as unknown.
            metrics["where_notes"] = record["where_notes"]
        if metrics.get("project", {}).get("measure", {}).get("count") == "food":
            metrics["measure_note"] = "food reads the hunger bar value (0–20), not a count of food items."
        if like:
            metrics["earlier_like_this"] = like
            metrics["earlier_note"] = ("Items you wrote before with much the same intent, and how they went; "
                                       "writing one of their ids again brings it back with its history.")
        if isinstance(project.get("skills"), list):
            here = (dimension_now() if dimension_now is not None else None) or "overworld"
            metrics["mounted_skills"] = [name for name, _item in mounted_skill_names(metrics["projects"], here)]
            metrics["skills_note"] = ("A newly mounted Skill's guidance arrives as a SKILL_MOUNTED message at the "
                                      "start of your next turn; one no longer held is announced as SKILL_UNMOUNTED.")
        if left_off:
            metrics["skills_not_mounted"] = left_off
            metrics["skills_not_mounted_note"] = (
                "The item is written with the Skills that fit, in the order you named them; these were left off it. "
                "To mount one of them, take a Skill off this or another item, or name it before the others.")
        if notices:
            metrics["note_limits"] = notices
        return ToolResult(True, "life_project_updated", False, metrics=metrics)

    revision = {"type": "integer", "minimum": 0,
                "description": "Use the revision shown. Independent project upserts can share it."}
    reason = {"type": "string", "maxLength": MAX_TEXT_CHARS,
              "description": "Optional change note. Required for retire. On creation it supplies a missing project.why."}
    text = {"type": ["string", "null"], "maxLength": MAX_TEXT_CHARS}
    stance = {"type": ["string", "null"], "maxLength": MAX_STANCE_CHARS}
    sentence = {"type": ["string", "null"], "maxLength": MAX_INTENT_CHARS, "description": _SENTENCE_HINT}
    point = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
    area = {"type": "object", "properties": {"from": point, "to": point}}
    places = {"type": "array", "minItems": 1, "maxItems": MAX_PLACES_WRITTEN, "items": {
        "type": "object", "required": ["at"], "additionalProperties": False, "properties": {
            "at": {"type": ["array", "string"], "items": {"type": "number"}},
            "dimension": text,
            "name": {"type": ["string", "null"], "maxLength": MAX_PLACE_NAME_CHARS},
            "note": {"type": ["string", "null"]},
            "role": {"type": ["string", "null"], "enum": [*PLACE_ROLES, None]},
            "area": {"type": ["object", "null"], "properties": {"from": point, "to": point}},
            "arrivals": {"type": ["array", "null"], "items": point, "maxItems": MAX_HOME_ARRIVALS},
            "holds": {"type": ["array", "null"], "maxItems": MAX_HOLDS, "items": {"type": "string", "maxLength": 64}},
            "gone": {"type": "boolean"},
        }}}
    belongings = {"type": ["array", "null"], "maxItems": MAX_BELONGINGS, "items": {"type": "object", "properties": {
        "owner": text, "pos": point, "area": area, "dimension": text, "said_by": text, "said_at": text, "note": text,
    }}}
    mine = {"type": ["object", "null"], "properties": {
        "areas": {"type": "array", "maxItems": MAX_AREAS, "items": {
            "type": "object", "properties": {
                "name": text, "from": point, "to": point, "dimension": text,
            },
        }},
        "containers": {"type": "array", "items": point, "maxItems": MAX_CONTAINERS},
    }}
    registry.register(RegisteredTool(
        "read_life",
        "Read your own life profile in this world: home and camps, the areas and containers that are yours, "
        "what players told you is theirs or shared, routine, personality, how you treat each player, the "
        "items on your plan ladder with the last results of each, and the items that finished and left it. "
        "With need_id or since_seq it reads instead a slice of the event log: the events of that need (every "
        "need if need_id is left out) after since_seq, oldest first, each {seq, at, need_id, kind, fact}; "
        "last_seq is the newest event. Every turn's input shows the events after your cursor merged per need; "
        "this reads the single events behind them. With view 'places' it reads instead every place PLACES "
        "lists, in full: {id, kind, dimension, pos, link (the portal's other end), stock {items, counted_at, "
        "complete}, seen_at, recorded_by (body or agent), recorded_at, name, use, role, area, arrivals, holds, "
        "site, gone}, and routes: the Body's latest walk between each two named places {from, to, dimension, "
        "walked_blocks, seconds, via_portal, last_at, died_on_way}.",
        {"type": "object", "properties": {
            "view": {"type": "string", "enum": ["places"],
                     "description": "Return the full places and routes view. It takes precedence over event filters."},
            "need_id": {"type": "string",
                        "description": "Select events for one ladder need. With since_seq alone, events cover all needs."},
            "since_seq": {"type": "integer", "minimum": 0,
                          "description": "Read events after this exclusive sequence cursor. Defaults to 0 for a need_id query."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200,
                      "description": "Maximum events in an event-log query, oldest first."}}, "additionalProperties": False},
        read, sidecar("read_life", "read_life", "life_query"), projector=shown,
    ))
    registry.register(RegisteredTool(
        "update_life",
        "Write or revise your own life profile. It persists across sessions in this world. Give only the "
        "fields that change; null removes one. Fields: places [{at, and what you write there}]: your words on "
        "places, each kept until you change it; at is [x, y, z] (with dimension: overworld, the_nether or "
        "the_end. Omitted dimension uses the world in your STATE, defaulting to the overworld if unknown), "
        "a place id from PLACES, or a name you gave; name (one place's), "
        f"note (keeps the first {MAX_PLACE_NOTE_CHARS} characters), role home or camp (one home: naming a new one ends "
        "the old one's role), area {from, to}, arrivals: up to "
        f"{MAX_HOME_ARRIVALS} cells you have stood in there (the feet cell), such as just inside the door, which "
        "going home walks to; holds [item ids, or patterns such as '*_log']: what a container keeps; gone true: "
        "the place is no longer there or was wrong (the Body seeing it again brings it back); null on a field "
        "takes it off; belongings: up to "
        f"{MAX_BELONGINGS} things players told you about, [{{owner: 'shared' or the player's name, pos or area "
        "{from, to}, dimension, said_by: who said it, said_at: when (left out, the time of this write), "
        "note}]: the Body does not open, store into, take from or break a player's things, and uses shared "
        "things but does not break them; mine {areas: [{name, from, to, dimension}], containers: [[x,y,z]]}: "
        "only places you made or claimed, never a player's; the Body may open and use them, and the blocks it "
        "placed itself, also outside the natural region; routine (text); rules [{when, then, where, call: "
        "{tool, arguments}}], e.g. when 'the Body is out in the open, not sealed in, and a zombie comes at it', then "
        "'fight it with the sword', call {tool: 'engage_entity', arguments: {target: 'nearest_hostile'}}; in "
        "arguments, 'nearest_hostile' stands for the nearest hostile mob (its position for a *_pos argument); "
        f"at most {MAX_RULES} rules, give the whole list; stance (text, at most {MAX_STANCE_CHARS} characters); "
        "how to write rules and a stance is in your instructions. "
        "posture {safe_within_s, safe_max_damage, better_by_s, health_time_price_s, step_damage_cap, "
        "reask_sooner_by_s, melee_order, meet_threats}: your thresholds, exchange rates, melee order and combat "
        "preference. Decision can retreat or defend even unarmed (defend), favor disengagement with immediate "
        "self-defence available (keep_away), or fight when it serves the goal (fight). With no Decision answer "
        "in danger, idle retreat is a fallback under defend and keep_away if available. The Body calculates who can "
        "reach the Body, by what way, in how many seconds and for how many health; how safe is safe enough and "
        "what a health is worth in walking are yours. Give only the fields you change; null on a field brings "
        "back the default of the hostile-survival Skill, which explains each one; read_life shows what is in force. "
        "personality (text); relationships [{player, note}]. "
        f"Each profile text field is limited to {MAX_TEXT_CHARS} characters. "
        f"The serialized profile is limited to {MAX_PROFILE_CHARS} characters; "
        f"change reasons retain the first {MAX_TEXT_CHARS} characters. " + _LIFE_TEXT_RULE,
        {"type": "object", "properties": {
            "changes": {"type": "object", "properties": {
                "reason": reason,
                PLACES_FIELD: places, "mine": mine, "belongings": belongings,
                "routine": text, "personality": text, "stance": stance,
                "posture": {"type": ["object", "null"], "additionalProperties": False, "properties": {
                    field: ({"type": ["string", "null"], "enum": [*posture_module.CHOICES[field], None]}
                            if field in posture_module.CHOICES else {"type": ["number", "null"], "minimum": 0})
                    for field in posture_module.FIELDS}},
                STANCE_WHERE: {"type": ["object", "null"], "description": (
                    "Optional. Give the future event that ends this stance in the where form of update_life_project. "
                    'For health falling to N or less use {"health":{"at_most":N}}. For alternative triggers use any. '
                    "Omit the check when it already holds or cannot express the end accurately. It is "
                    "kept on the stance written in this change, or on the one you have; a new stance written "
                    "without it has none. When the Body's facts show it met, the reflex layer is told so when it "
                    "judges whether your reading still holds. null removes it.")},
                "rules": {"type": ["array", "null"], "maxItems": MAX_RULES, "items": {
                    "type": "object", "properties": {
                        "id": {"type": "string", "maxLength": 64},
                        "when": text, "then": text,
                        "offer": {"type": "string", "enum": ["use_owned_bed"],
                                  "description": "Let Decision choose a reachable bed I placed. No automatic use."},
                        "version": {"type": "integer", "minimum": 1},
                        "valid_for": {"type": "string", "enum": ["session", "encounter"]},
                        "for_s": {"type": "number", "exclusiveMinimum": 0},
                        "until": {"type": ["object", "null"]},
                        "reason": {"type": "string", "maxLength": 240},
                        "where": {"type": ["object", "null"], "description": RULE_WHERE_HINT},
                        "call": {"type": "object", "properties": {
                            "tool": {"type": "string"}, "arguments": {"type": "object"}}},
                    }}},
                "relationships": {"type": ["array", "null"], "maxItems": MAX_RELATIONSHIPS,
                                  "items": {"type": "object", "properties": {"player": text, "note": text}}},
            }, "additionalProperties": False},
            "expected_revision": revision, "reason": reason,
        }, "required": ["changes", "expected_revision"], "additionalProperties": False},
        update, sidecar("update_life", "write_life", "life_write"), projector=shown_write,
    ))
    registry.register(RegisteredTool(
        "update_life_project",
        "Edit one persistent need. For a live item measure.target or program.timeout_s alone keeps the rest. "
        "For open work give intent, measure and rules with when, then and call, omitting program and template. "
        "Decision can choose any available call each idle turn while the need is open. "
        "Use rule.where for hard prerequisites and standing=false for a single batch. "
        "For a fixed method, program or template "
        "supplies one method. Tell Decision when it applies. The ledger counts have, target and "
        "gap on every frame. For one batch set standing=false: once measured, spending it does not reopen "
        "the need. New holds/box goals default to one batch, counts to stock. Templates can specify "
        "either. Set standing=true to replenish after use. "
        f"At most {MAX_OPEN_NEEDS} of your needs are active at once; mark one paused or retire one to open "
        "another. Marking an item paused or done, or removing it, stops its run that goes on. area, if given, names one of your mine.areas. "
        "Use calls that are safe to repeat (farm_area harvests only ripe crops, build_schematic skips "
        "placed blocks). References a call's arguments may hold, bound on the Body's facts when the step starts: "
        "{\"nearest_animal\": \"sheep\"} or {\"nearest_hostile\": "
        "\"zombie\"} (with \"within\": n and \"give\": \"position\", \"id\" or \"kind\"), {\"unworn_armour\": "
        "\"iron\"}, {\"carried\": \"logs\"} or {\"carried\": \"pickaxe\", \"tier\": \"stone\"}, {\"count_of\": "
        "\"raw_iron\"}, {\"smeltable\": \"raw_iron\"} (how many of those carried the fuel carried can smelt), "
        "{\"below_body\": 3} (the height three blocks below the Body, a dig_down target_y), "
        "{\"known_block\": \"furnace\", \"within\": 32} (the nearest furnace of the Body's own record, or a bed "
        "it placed). Upsert merges the given fields into the existing item; a field left out or null keeps "
        "its old value, so to drop an item's program or area, remove the item and write it again; without before a "
        "new item goes last and a changed one keeps its place. "
        f"Limits: id 48 characters, intent and when {MAX_INTENT_CHARS} each, why {MAX_TEXT_CHARS}, note keeps the first {MAX_TEXT_CHARS}; "
        "the profile limits of update_life apply. Write in English, except why, with coordinates you have "
        "actually read and their dimension.",
        {"type": "object", "properties": {
            "operation": {"type": "string", "enum": ["upsert", "remove", "retire"], "description": (
                "Defaults to upsert for a live edit, new id with intent, or intent plus program/template. "
                "Retire removes the need and keeps the reason in its history.")},
            "project": {"type": "object", "required": ["id"], "properties": {
                "reason": reason,
                "id": {"type": "string", "maxLength": 48, "pattern": "^[a-z0-9][a-z0-9-]{0,47}$"},
                "template": {"type": ["string", "null"], "maxLength": 2 * MAX_SKILL_NAME_CHARS + 1,
                             "description": (
                                 "'<skill>/<item id>': a program template listed under Ladder items in AVAILABLE_SKILLS. "
                                 "Give your own when and any checked where beside it. The Skill is mounted on the item.")},
                "intent": {**sentence, "description": _INTENT_HINT}, "when": {**sentence, "description": _WHEN_HINT},
                "measure": {"type": ["object", "null"], "description": (
                    "The done test the program counts: count: an item id or category (logs, buckets) in the "
                    "inventory, or one of health, food, oxygen, y; include_stored: count the remembered chests too; "
                    "box [[x, y, z], [x, y, z]] (at most 512 cells): count the blocks of that kind standing in the "
                    "box instead. Its dimension defaults to the world you saw when writing it (a portal "
                    "frame, a house's walls, a farm's plot). In a box, optional properties restrict the count "
                    "to matching block states (e.g. lit=true for redstone_lamp). target is the number needed. Or holds: a "
                    "where predicate the world must satisfy, for a need that is a state rather than a count carried "
                    "(a bed placed: {\"any\": [{\"item\": \"bed\"}, {\"near_block\": \"bed\"}]}; a dimension reached); "
                    "it is read every frame and closes the need when it holds."),
                    "properties": {"holds": {"type": "object"}, "count": {"type": "string"}, "target": {"type": "number", "minimum": 0},
                                   "include_stored": {"type": "boolean"},
                                   "properties": {"type": "object", "minProperties": 1,
                                                  "additionalProperties": {"type": ["string", "integer", "boolean"]}},
                                   "box": {"type": "array", "items": {"type": "array", "items": {"type": "integer"},
                                                                      "minItems": 3, "maxItems": 3},
                                           "minItems": 2, "maxItems": 2},
                                   "dimension": {"type": "string"}}},
                "pace": {"type": ["object", "null"], "description": (
                    "When the gap does not close by gap_down_by within within_s seconds, that is said to you."),
                    "properties": {"gap_down_by": {"type": "number", "exclusiveMinimum": 0},
                                   "within_s": {"type": "number", "exclusiveMinimum": 0}}},
                "where": {"type": ["object", "null"], "description": WHERE_HINT},
                "place": {"type": ["string", "null"], "maxLength": MAX_PLACE_NAME_CHARS, "description": (
                    "The name of one of your places (update_life places) this item goes to; LADDER says how far it "
                    "is and how long the last walk there took. An empty string removes it.")},
                "note": {"type": ["string", "null"], "description": _NOTE_HINT}, "why": {**text, "description": "In any language. " + _NOTE_HINT},
                "area": {"type": ["string", "null"], "maxLength": MAX_TEXT_CHARS},
                "status": {"type": ["string", "null"], "enum": [*PROJECT_STATUSES, None]},
                "standing": {"type": ["boolean", "null"]},
                "program": {"type": ["object", "null"], "description": (
                    "The item's how as a program: the reflex layer runs it whenever it chooses "
                    "this item on a free Body, as run_body_program runs yours, and its end is the item's try. "
                    "Write the item's when for when it fits, not a wait inside the code."),
                    "minProperties": 1, "additionalProperties": False,
                    "properties": {"code": {"type": "string"}, "timeout_s": {"type": "number"}}},
                "skills": {"type": ["array", "null"], "maxItems": MAX_MOUNTED_SKILLS,
                           "items": {"type": "string", "maxLength": MAX_SKILL_NAME_CHARS},
                           "description": (
                               _SKILLS_HINT + f" At most {MAX_MOUNTED_SKILLS} Skills and {MAX_MOUNTED_SKILL_CHARS} "
                               "characters are mounted in all; a write that would pass that keeps the Skills that "
                               "fit, in the order named, and the result says which were left off and why.")},
                "stance": {**stance, "description": "Where the Body will be while this item runs."},
                "rules": {"type": ["array", "null"], "maxItems": MAX_RULES, "description": (
                    "With measure and no program, offer these ordinary calls for this project. With a program, "
                    "rules apply only while it runs. Timed orders are separate."), "items": {
                    "type": "object", "properties": {
                        "id": {"type": "string", "maxLength": 64},
                        "when": text, "then": text,
                        "offer": {"type": "string", "enum": ["use_owned_bed"],
                                  "description": "Let Decision choose a reachable bed I placed. No automatic use."},
                        "version": {"type": "integer", "minimum": 1},
                        "valid_for": {"type": "string", "enum": ["session", "encounter"]},
                        "for_s": {"type": "number", "exclusiveMinimum": 0},
                        "until": {"type": ["object", "null"]},
                        "reason": {"type": "string", "maxLength": 240},
                        "where": {"type": ["object", "null"], "description": RULE_WHERE_HINT},
                        "call": {"type": "object", "properties": {
                            "tool": {"type": "string"}, "arguments": {"type": "object"}}},
                    }}},
            }},
            "before": {"type": ["string", "null"], "maxLength": 48,
                       "description": "Upsert only: the id of the item this one goes in front of (new or moved)."},
            "expected_revision": revision, "reason": reason,
        }, "required": ["project", "expected_revision"], "additionalProperties": False},
        update_project, sidecar("update_life_project", "write_life", "life_write"), projector=shown_write,
    ))


def _rules(rules: Any) -> list[dict[str, Any]]:
    """A call-rule offers that Body call for when its condition holds.
    Without a call, the chooser reads the Agent's standing instruction in
    every frame and picks among the concrete actions on offer."""
    if not isinstance(rules, list) or len(rules) > MAX_RULES:
        raise LifeProfileError(f"rules must be a list of at most {MAX_RULES}")
    out = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, Mapping):
            raise LifeProfileError(f"rules[{index}] must be an object with when, then and call")
        row = {"when": _text(rule.get("when"), f"rules[{index}].when"),
               "then": _text(rule.get("then"), f"rules[{index}].then")}
        if rule.get("id") is not None:
            row["id"] = _text(rule.get("id"), f"rules[{index}].id")
        version = rule.get("version")
        if version is not None:
            if not isinstance(version, int) or isinstance(version, bool) or version < 1:
                raise LifeProfileError(f"rules[{index}].version must be a positive integer")
            row["version"] = version
        valid_for = rule.get("valid_for")
        if valid_for is not None:
            if valid_for not in ("session", "encounter"):
                raise LifeProfileError(f"rules[{index}].valid_for must be session or encounter")
            row["valid_for"] = valid_for
        for_s = rule.get("for_s")
        if for_s is None and "for" in rule:
            for_s = rule.get("for")
        if for_s is not None:
            if not isinstance(for_s, (int, float)) or isinstance(for_s, bool) or for_s <= 0:
                raise LifeProfileError(f"rules[{index}].for_s must be a positive number")
            row["for_s"] = float(for_s)
        until = rule.get("until")
        if until is not None:
            problems = guards.check(until, f"rules[{index}].until")
            if problems:
                raise LifeProfileError("; ".join(problem.removesuffix(guards.UNREAD).rstrip(".") for problem in problems))
            row["until"] = json.loads(json.dumps(until))
        if rule.get("reason") is not None:
            row["reason"] = _text(rule.get("reason"), f"rules[{index}].reason")[:240]
        where = rule.get("where")
        if where is not None and where != {}:
            problems = guards.check(where, f"rules[{index}].where")
            if problems:
                raise LifeProfileError("; ".join(problem.removesuffix(guards.UNREAD).rstrip(".") for problem in problems)
                                       + ". A rule's where is kept only when the program reads all of it.")
            row["where"] = json.loads(json.dumps(where))
        call = rule.get("call")
        if rule.get("offer") is not None:
            if rule["offer"] != "use_owned_bed" or call is not None:
                raise LifeProfileError(f"rules[{index}].offer takes use_owned_bed without a call")
            row["offer"] = rule["offer"]
        if call is not None:
            if not isinstance(call, Mapping) or not isinstance(call.get("tool"), str) or not call["tool"].strip():
                raise LifeProfileError(f"rules[{index}].call must be an object with tool and arguments")
            arguments = call.get("arguments", {})
            if not isinstance(arguments, Mapping):
                raise LifeProfileError(f"rules[{index}].call.arguments must be an object")
            row["call"] = {"tool": call["tool"].strip(), "arguments": json.loads(json.dumps(arguments))}
        out.append(row)
    return out


def check_rule_calls(rules: Iterable[Mapping[str, Any]], registry: Any) -> None:
    """Each rule calls a registered Body tool with arguments its schema accepts;
    "nearest_hostile" stands for the nearest hostile mob of the frame."""
    from jsonschema import Draft202012Validator
    from minebot.app.reflex_question import NEAREST_HOSTILE

    for index, rule in enumerate(rules):
        if "call" not in rule:
            continue
        tool = rule["call"]["tool"]
        if tool not in registry or not registry.get(tool).sidecar.can_mutate_body or not registry.get(tool).sidecar.model_visible:
            raise LifeProfileError(f"rules[{index}].call.tool {tool!r} is not a Body tool")
        # A position bound from the frame is checked as one.
        bound = {key: [0.0, 0.0, 0.0] if value == NEAREST_HOSTILE and (key == "pos" or key.endswith("_pos")) else value
                 for key, value in rule["call"]["arguments"].items()}
        errors = sorted(Draft202012Validator(registry.get(tool).input_schema).iter_errors(bound), key=str)
        if errors:
            raise LifeProfileError(f"rules[{index}].call.arguments: {errors[0].message}")


def _mine(mine: Any) -> dict[str, Any]:
    if not isinstance(mine, Mapping):
        raise LifeProfileError("mine must be an object with areas and containers")
    out: dict[str, Any] = {}
    areas = mine.get("areas") or []
    if not isinstance(areas, list) or len(areas) > MAX_AREAS:
        raise LifeProfileError(f"mine.areas must be a list of at most {MAX_AREAS}")
    names = set()
    out["areas"] = []
    for index, area in enumerate(areas):
        if not isinstance(area, Mapping):
            raise LifeProfileError(f"mine.areas[{index}] must be an object")
        name = _text(area.get("name"), f"mine.areas[{index}].name")
        if name in names:
            raise LifeProfileError(f"mine.areas has two areas named {name!r}")
        names.add(name)
        row = {"name": name, "from": _point(area.get("from"), f"mine.areas[{index}].from"),
               "to": _point(area.get("to"), f"mine.areas[{index}].to")}
        _dimension(area, row, f"mine.areas[{index}].dimension")
        out["areas"].append(row)
    containers = mine.get("containers") or []
    if not isinstance(containers, list) or len(containers) > MAX_CONTAINERS:
        raise LifeProfileError(f"mine.containers must be a list of at most {MAX_CONTAINERS}")
    out["containers"] = [_point(item, f"mine.containers[{index}]") for index, item in enumerate(containers)]
    return out


def _place(place: Any, name: str, *, outpost: bool = False) -> dict[str, Any]:
    """The home or one outpost: where it is, and which container keeps what."""
    if not isinstance(place, Mapping):
        raise LifeProfileError(f"{name} must be an object with " + ("name, pos and dimension" if outpost else "pos"))
    out: dict[str, Any] = {"pos": _point(place.get("pos"), f"{name}.pos")}
    if outpost:
        out["name"] = _text(place.get("name"), f"{name}.name")
        if place.get("dimension") is None:
            raise LifeProfileError(f"{name}.dimension is needed: overworld, the_nether or the_end")
    else:
        _optional_text(place, out, "name", f"{name}.name")
    _dimension(place, out, f"{name}.dimension")
    if place.get("area") is not None:
        out["area"] = _area(place["area"], f"{name}.area")
    arrivals = place.get("arrival_positions")
    if arrivals is not None:
        if not isinstance(arrivals, list) or len(arrivals) > MAX_HOME_ARRIVALS:
            raise LifeProfileError(f"{name}.arrival_positions must be a list of at most {MAX_HOME_ARRIVALS} positions")
        out["arrival_positions"] = [
            _point(point, f"{name}.arrival_positions[{index}]") for index, point in enumerate(arrivals)]
    if place.get("storage") is not None:
        out["storage"] = _storage(place["storage"], f"{name}.storage")
    _optional_text(place, out, "note", f"{name}.note")
    return out


def _storage(rows: Any, name: str) -> list[dict[str, Any]]:
    if not isinstance(rows, list) or len(rows) > MAX_CONTAINERS:
        raise LifeProfileError(f"{name} must be a list of at most {MAX_CONTAINERS} containers")
    out: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        where = f"{name}[{index}]"
        if not isinstance(row, Mapping):
            raise LifeProfileError(f"{where} must be an object with pos and holds")
        entry: dict[str, Any] = {"pos": _point(row.get("pos"), f"{where}.pos")}
        if any(other["pos"] == entry["pos"] for other in out):
            raise LifeProfileError(f"{name} has two rows for {entry['pos']}; put all its items in one row")
        entry["holds"] = _holds(row.get("holds"), f"{where}.holds")
        _optional_text(row, entry, "note", f"{where}.note")
        out.append(entry)
    return out


def _holds(holds: Any, name: str) -> list[str]:
    if not isinstance(holds, list) or not holds or len(holds) > MAX_HOLDS:
        raise LifeProfileError(f"{name} must be a list of 1 to {MAX_HOLDS} item ids or patterns such as *_log")
    out = []
    for position, item in enumerate(holds):
        pattern = block_name(item) if isinstance(item, str) else ""
        if not _ITEM_PATTERN.fullmatch(pattern):
            raise LifeProfileError(f"{name}[{position}] must be an item id such as cobblestone or a pattern such as *_log")
        out.append(pattern)
    return out


def legacy_site_places(profile: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The home and outposts of a profile written before places were kept in the world record, as
    world_record.mark_places takes them: each site with its role, each storage row as a place that holds,
    one place where a site and its container share a cell."""
    places: dict[str, dict[str, Any]] = {}
    sites = []
    if profile.get("home") is not None:
        sites.append(("home", _place(profile["home"], "home")))
    outposts = profile.get("outposts")
    if outposts is not None:
        if not isinstance(outposts, list) or len(outposts) > MAX_OUTPOSTS:
            raise LifeProfileError(f"outposts must be a list of at most {MAX_OUTPOSTS}")
        sites += [("camp", _place(item, f"outposts[{index}]", outpost=True)) for index, item in enumerate(outposts)]
    for role, site in sites:
        dimension = site.get("dimension")
        mark = places.setdefault(place_id(dimension, site["pos"]), {
            "id": place_id(dimension, site["pos"]), "dimension": dimension, "pos": list(site["pos"])})
        mark["role"] = role
        for field, key in (("name", "name"), ("note", "use"), ("area", "area"), ("arrival_positions", "arrivals")):
            if site.get(field) is not None:
                mark[key] = copy.deepcopy(site[field])
        for row in site.get("storage") or ():
            box = places.setdefault(place_id(dimension, row["pos"]), {
                "id": place_id(dimension, row["pos"]), "dimension": dimension, "pos": list(row["pos"])})
            box["holds"] = list(row["holds"])
            if row.get("note") is not None:
                box.setdefault("use", row["note"])
    return list(places.values())


def _place_at(at: Any, dimension: Any, names: Mapping[str, str], marks: Mapping[str, Mapping[str, Any]],
              where: str) -> dict[str, Any]:
    """{id, dimension, pos} of the place an item's at names: a point [x, y, z] (in its dimension, the overworld
    when left out), a place id such as overworld@1,64,-3, or the name of one of your places."""
    if isinstance(at, str) and at.strip():
        text = at.strip()
        matched = _PLACE_ID.fullmatch(text)
        if matched:
            dimension_of = dimension_id(matched.group(1))
            pos = [int(matched.group(axis)) for axis in (2, 3, 4)]
            return {"id": place_id(dimension_of, pos), "dimension": dimension_of, "pos": pos}
        known = names.get(text.casefold())
        if known is None:
            close = difflib.get_close_matches(text.casefold(), list(names), n=3, cutoff=0.4)
            said = [marks[names[name]]["name"] for name in close]
            raise LifeProfileError(f"{where}.at: no place of yours is named {text!r}"
                                   + (f"; the closest names are {', '.join(repr(name) for name in said)}" if said
                                      else "; give a point [x, y, z] or a place id from PLACES"))
        mark = marks[known]
        return {"id": mark["id"], "dimension": mark.get("dimension"), "pos": list(mark["pos"])}
    pos = block_pos(_point(at, f"{where}.at"))
    target: dict[str, Any] = {}
    _dimension({"dimension": dimension} if dimension is not None else {}, target, f"{where}.dimension")
    dimension_of = target.get("dimension") or "minecraft:overworld"
    return {"id": place_id(dimension_of, pos), "dimension": dimension_of, "pos": pos}


def _belonging(item: Any, name: str) -> dict[str, Any]:
    """What a player said is theirs, or that you share: whose, where, and who said so."""
    if not isinstance(item, Mapping):
        raise LifeProfileError(f"{name} must be an object with owner, pos or area, dimension and said_by")
    out: dict[str, Any] = {"owner": _text(item.get("owner"), f"{name}.owner")}
    if (item.get("pos") is None) == (item.get("area") is None):
        raise LifeProfileError(f"{name} needs either pos or area, not both")
    if item.get("pos") is not None:
        out["pos"] = _point(item["pos"], f"{name}.pos")
    else:
        out["area"] = _area(item["area"], f"{name}.area")
    if item.get("dimension") is None:
        raise LifeProfileError(f"{name}.dimension is needed: overworld, the_nether or the_end")
    _dimension(item, out, f"{name}.dimension")
    out["said_by"] = _text(item.get("said_by"), f"{name}.said_by")
    _optional_text(item, out, "said_at", f"{name}.said_at")
    _optional_text(item, out, "note", f"{name}.note")
    return out


def _stamp_belongings(profile: dict[str, Any], before: Mapping[str, Any]) -> None:
    """A belonging written without said_at keeps the time it was first written."""
    def key(item: Mapping[str, Any]) -> str:
        return json.dumps([item.get(name) for name in ("owner", "pos", "area", "dimension", "said_by")])

    known = {key(item): item.get("said_at") for item in before.get("belongings") or []}
    for item in profile.get("belongings") or []:
        if "said_at" not in item:
            item["said_at"] = known.get(key(item)) or _now()


def _area(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise LifeProfileError(f"{name} must be an object with from and to")
    return {"from": _point(value.get("from"), f"{name}.from"), "to": _point(value.get("to"), f"{name}.to")}


def _dimension(source: Mapping[str, Any], target: dict[str, Any], name: str) -> None:
    """``overworld`` is kept as ``minecraft:overworld``; left out stays out (the overworld)."""
    if source.get("dimension") is not None:
        value = dimension_id(_text(source["dimension"], name))
        if not value or not _DIMENSION_ID.fullmatch(value):
            raise LifeProfileError(f"{name} must be overworld, the_nether or the_end")
        target["dimension"] = value


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _point(value: Any, name: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3 or not all(_number(item) for item in value):
        raise LifeProfileError(f"{name} must be three numbers [x, y, z]")
    return [float(item) if isinstance(item, float) else item for item in value]


def _text(value: Any, name: str, *, limit: int = MAX_TEXT_CHARS, hint: str = "") -> str:
    if not isinstance(value, str) or not value.strip():
        raise LifeProfileError(f"{name} must be non-empty text")
    if len(value) > limit:
        raise LifeProfileError(f"{name} is {len(value)} characters; the limit is {limit}" + (f". {hint}" if hint else ""))
    return value.strip()


def _posture(value: Any) -> dict[str, Any]:
    try:
        return posture_module.check(value)
    except posture_module.PostureError as exc:
        raise LifeProfileError(str(exc)) from exc


def _merged_posture(written: Any, change: Any) -> dict[str, Any] | None:
    """The posture after a write that names only the fields it changes: a field given as null goes back to
    the Skill's default; nothing left means no posture of the Agent's own."""
    given = _posture(change)
    merged = {**(written if isinstance(written, Mapping) else {}), **given}
    for field in change:
        if change[field] is None:
            merged.pop(field, None)
    return merged or None


def _stance(value: Any) -> dict[str, str]:
    """A stance the Agent writes is text; it is kept with when it was written,
    so a frame can say its age and a death can end it."""
    if isinstance(value, Mapping):
        at = value.get("at")
        if not isinstance(at, str) or _stance_time(at) is None:
            raise LifeProfileError("stance.at must be a UTC time such as 2026-11-07T12:00:00Z")
        out = {"text": _text(value.get("text"), "stance.text", limit=MAX_STANCE_CHARS), "at": at}
        if value.get("ends_where") is not None:
            out["ends_where"] = json.loads(json.dumps(value["ends_where"]))
        return out
    return {"text": _text(value, "stance", limit=MAX_STANCE_CHARS,
                          hint="Say where the Body is, what keeps it there and what would end it, briefly."),
            "at": _now()}


def _stance_where(profile: dict[str, Any], changes: Mapping[str, Any],
                  facts: Mapping[str, Any] | None) -> list[str]:
    """Put the stance's end condition on the stance the profile now holds; what
    cannot be kept or read is said, nothing is refused."""
    ends = changes[STANCE_WHERE]
    stance = profile.get("stance")
    if not isinstance(stance, dict):
        return ([] if ends in (None, {}) else
                ["stance_where was not kept: there is no stance for it to end; write it with a stance."])
    if ends in (None, {}):
        stance.pop("ends_where", None)
        return []
    notes = guards.check(ends, STANCE_WHERE)
    # A condition describing the present can instantly invalidate a new stance.
    # Keep the prose for Decision. Unknown facts leave the future check intact.
    if facts and not notes and guards.verdict(ends, facts) == guards.HOLDS:
        stance.pop("ends_where", None)
        return ["stance_where already holds on the latest Body facts. Kept the stance text and omitted the "
                "check. Write the change that ends it. Check at_most versus at_least and any versus all."]
    stance["ends_where"] = json.loads(json.dumps(ends))
    return notes


# Words that put an item at dusk or night (English and Chinese). An item
# whose words say so but whose where admits neither belongs to the day and is
# not offered then; the receipt reminds the Agent, the write is kept.
_NIGHT_WORDS = re.compile(r"\b(night|nights|nightfall|dusk|before dark|after dark|sunset)\b|夜|黄昏|天黑", re.I)


def phase_reminder(project: Mapping[str, Any]) -> list[str]:
    """A reminder, never a refusal: the item's words speak of dusk or night
    and its where (and its options') admit neither."""
    words = " ".join(str(project.get(key) or "") for key in ("intent", "when"))
    if not _NIGHT_WORDS.search(words):
        return []
    phases = guards.item_phases(project)
    if phases & {"dusk", "night"}:
        return []
    names = [name for key, name in (("day", "the day"), ("nether", "the Nether"), ("end", "the End")) if key in phases]
    belongs = ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1] if names else "no phase"
    return [f"{project.get('id')}: its words speak of dusk or night, but its where admits neither, so it "
            f"belongs to {belongs} and is not offered at dusk or at night. To have it "
            "offered then, add {\"daylight\": [\"dusk\", \"night\"]} (or the one it needs) to its where."]


# A count, a health, a hunger or a height in when's words. Decision reads when as words and compares no
# numbers, so such a number takes effect only in where; the receipt says the where form for what it names.
# Only these kinds near a number are said: a number they do not name is left unsaid rather than guessed at.
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                 "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20}
_HOSTILE_KINDS = ("blaze", "zombie", "skeleton", "creeper", "spider", "enderman", "endermen", "ghast", "piglin",
                  "hoglin", "witch", "slime", "magma cube", "drowned", "husk", "stray", "phantom", "pillager",
                  "wither skeleton", "silverfish", "endermite", "guardian", "shulker", "vindicator", "evoker",
                  "ravager", "zoglin")
_ANY_HOSTILE = ("hostile", "mob", "monster", "enemy", "enemies")
# Kind names whose plural is not the singular plus (e)s, said back as the singular.
_IRREGULAR_PLURALS = {"endermen": "enderman"}
_NUMBER_KINDS = {
    "health": r"health|hp",
    "hunger": r"hunger|food",
    "y": r"y|height|altitude",
    "hostiles": "(?:" + "|".join(sorted((*_HOSTILE_KINDS, *_ANY_HOSTILE), key=len, reverse=True)) + r")(?:e?s)?",
}
_NUM = r"(\d+(?:\.\d+)?|" + "|".join(_NUMBER_WORDS) + ")"
_GAP = r"((?:[^\w]+[a-z]+){0,3}?[^\w]+)"
_AT_MOST = re.compile(r"\b(below|under|less|fewer|at most|no more|or less|or fewer|lower|max)\b|<|≤")
_STRICT = re.compile(r"\b(below|under|less than|fewer than|above|over|more than|higher than)\b|<(?!=)|>(?!=)")


def _said_number(text: str) -> float:
    return float(_NUMBER_WORDS.get(text, text))


def _where_keys(where: Any) -> set[str]:
    if isinstance(where, Mapping):
        return set(where) | {key for value in where.values() for key in _where_keys(value)}
    if isinstance(where, list):
        return {key for value in where for key in _where_keys(value)}
    return set()


# Words before the number that turn the comparison around: "no fight below 16 health" may start at 16 or more.
_NEGATED = re.compile(r"\b(no|not|never|don't|dont|without|unless)\b")


def _number_where(kind: str, word: str, number: float, window: str, negated: bool = False) -> dict[str, Any]:
    at_most = bool(_AT_MOST.search(window))
    if _STRICT.search(window):
        number += -1 if at_most else 1
    if negated:
        number += 1 if at_most else -1
        at_most = not at_most
    bound = {"at_most" if at_most else "at_least": int(number) if number == int(number) else number}
    if kind != "hostiles":
        return {kind: bound}
    named = next((name for name in _HOSTILE_KINDS if word.startswith(name)), None)
    named = _IRREGULAR_PLURALS.get(named, named)
    return {"hostiles": named.replace(" ", "_") if named else "any", **bound, "within": 8}


def number_reminder(when: Any, where: Any, name: str) -> list[str]:
    """One sentence, never a refusal, when when's words compare a health, hunger, height or hostile count
    that the entry's where does not cover."""
    text = " ".join(str(when or "").lower().split())
    covered = _where_keys(where)
    forms: list[dict[str, Any]] = []
    for kind, words in _NUMBER_KINDS.items():
        if kind in covered:
            continue
        for pattern, number_at, word_at in ((rf"\b{_NUM}\b{_GAP}\b({words})\b", 1, 3),
                                            (rf"\b({words})\b{_GAP}{_NUM}\b", 3, 1)):
            match = re.search(pattern, text)
            if match is None or "block" in match.group(2) or text[match.end():].lstrip().startswith("block"):
                continue  # a distance in blocks, not a count
            # The words that say which way it compares: two before, the match, two after.
            window = " ".join([*text[:match.start()].split()[-2:], match.group(0), *text[match.end():].split()[:2]])
            forms.append(_number_where(kind, match.group(word_at), _said_number(match.group(number_at)), window,
                                       negated=bool(_NEGATED.search(text[:match.start()]))))
            break
    if not forms:
        return []
    form = forms[0] if len(forms) == 1 else {"all": forms}
    return [f"{name}: Decision reads when as words and does not compare numbers, so the number in it has no "
            f"effect; to make it take effect put it in where: {json.dumps(form)}."]


def project_where_problems(project: Mapping[str, Any]) -> list[str]:
    """What the program cannot read in an item's where."""
    project_id = project.get("id")
    return guards.check(project["where"], f"{project_id}.where") if "where" in project else []


def _item_stance(value: Any, project_id: str) -> dict[str, str]:
    """A stance written on a ladder item: set in frames by the item's first
    successful Body result."""
    if isinstance(value, Mapping):
        value = value.get("text")
    return {"text": _text(value, f"{project_id}.stance", limit=MAX_STANCE_CHARS)}


def _stance_time(at: Any) -> datetime | None:
    try:
        return datetime.strptime(str(at), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def stance_written_at(profile: Mapping[str, Any] | None) -> tuple[str, datetime] | None:
    """The stance text and when it was written, if the profile holds one."""
    stance = (profile or {}).get("stance")
    if not isinstance(stance, Mapping) or not isinstance(stance.get("text"), str) or not stance["text"].strip():
        return None
    at = _stance_time(stance.get("at"))
    return None if at is None else (stance["text"].strip(), at)


def stance_cleared_at(profile: Mapping[str, Any] | None) -> datetime | None:
    """When the Agent last cleared its stance with update_life, if after its last write."""
    return _stance_time((profile or {}).get("stance_cleared_at"))


def _optional_text(source: Mapping[str, Any], target: dict[str, Any], key: str, name: str, *,
                   limit: int = MAX_TEXT_CHARS, hint: str = "") -> None:
    if source.get(key) is not None:
        target[key] = _text(source[key], name, limit=limit, hint=hint)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = [
    "LifeProfileError", "LifeProfileUnreadable", "LifeRevisionConflict", "LifeStore", "check_rule_calls", "life_file_path",
    "legacy_site_places", "life_intent", "life_summary", "load_profile", "normalize_profile", "normalize_project", "stance_written_at",
    "MAX_STANCE_CHARS",
    "MAX_MOUNTED_SKILLS", "MAX_MOUNTED_SKILL_CHARS", "SkillMountError", "mounted_skill_names", "project_skills",
    "register_life_tools",
]
