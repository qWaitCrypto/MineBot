"""The deviations that wake the Agent: a durable event log, a cursor per reader, and the one wake channel.

A need is a gap the Body fills while the Agent thinks. The Agent
hears of it only when the ledger deviates from what the Agent expected: a gap grew, the pace the Agent wrote
was missed, the work left runs low while the Body still works, no need can be worked now, or a fact the need
cares about appeared. Decision calling the Agent is a deviation too: the Agent's own call goes on, and a
step Decision handed back ends with it. So is Decision falling silent: requests left unanswered for a stretch
while the Body goes on with its fallback choices; when answers return the Agent is told without being woken.
Any other end of a step on a need (completed, stalled, put down) is one try on that need and one step_ended
notification, and wakes nobody by itself.

The log is the source of truth. Every deviation is appended with a sequence number and never removed; the
Agent's cursor is the last sequence it has read. Merging per need only shapes how the next turn's input
shows them. Every model call reads the ledger in LADDER (ledger.need_line) and each turn's input opens with
the events since the cursor, so a new turn after a compaction or a restart picks up from those two alone. An
event made while the Agent thinks waits in the log and is told when that turn ends. Nothing is sent on a
timer of the program's: a later turn the Agent asked for is kept in the log as review_requested, so a
restart arms it again.

The ledger's own detection (minebot/app/ledger.py, ledger_deviations) is read through deviations_between.
"""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from minebot.app.file_writer import FileWriter
from minebot.brain.plain_facts import plain

GAP_GREW = "gap_grew"
PACE_MISSED = "pace_missed"
NOTHING_WORKABLE = "nothing_workable"
RELEVANT_FACT = "relevant_fact"
# The work the ledger holds ends within the low-water mark while the Body still works (ledger.work_held).
RUNNING_LOW = "running_low"
# The deviations the ledger reports.
DEVIATIONS = (GAP_GREW, PACE_MISSED, NOTHING_WORKABLE, RELEVANT_FACT, RUNNING_LOW)
# Decision chose to call the Agent: the Agent's own call goes on, a step it handed back has ended.
DECISION_CALLED = "decision_called_agent"
# Decision has left requests unanswered for a stretch (decision_client.SILENT_AFTER_S): said once per outage.
DECISION_SILENT = "decision_silent"
# What the Agent asked for itself: a later turn to think (review_in).
THINK_TURN = "think_turn"
# The Body works a ledger the Agent wrote in a short request: one planning turn reviews it (effort_routing.py).
PLAN_TURN = "plan_turn"
# The wakes that travel their own ways: the Body died, the player spoke, a question the Body cannot go on
# without. ATTENTION below says how each claims the Agent; none is dropped or merged.
DEATH, USER_MESSAGE, DIRECT_QUESTION = "death", "user_message", "direct_question"
# A protection action ended while the Body was still getting hurt.
PROTECTION_NOT_HELPING = "protection_not_helping"
# Inside one protection episode the Body is still harmed and every act protection can offer already ran there without
# effect: said once per episode and cause, a decision only the Agent can make.
PERSISTENT_INEFFECTIVE_PROTECTION = "persistent_ineffective_protection"
# What only the Agent can settle about its own words and plans: Decision reads that the stance no longer holds,
# the same act Decision started keeps failing the same way, no home cell can be stood in, protection resumed the
# Agent's work while the Body was harmed or with no program step to say it in.
STANCE_LEFT, SAME_FAILURE, HOME_BLOCKED = "stance_left", "same_failure_repeated", "home_blocked"
WORK_RESUMED = "work_resumed_after_protection"
KINDS = frozenset((*DEVIATIONS, DECISION_CALLED, DECISION_SILENT, THINK_TURN, PLAN_TURN, PROTECTION_NOT_HELPING,
                   PERSISTENT_INEFFECTIVE_PROTECTION, STANCE_LEFT, SAME_FAILURE, HOME_BLOCKED, WORK_RESUMED))
# Events that wake nobody: a Body step ended (completed, stalled, put down), with its factual outcome. They
# ride on the next tool result of a turn in progress, or on the next turn's input, like a task notification.
STEP_ENDED = "step_ended"
# The Agent asked for a later turn of its own (review_in {after_s, about}): kept so a restart arms it again.
REVIEW_REQUESTED = "review_requested"
# A turn ended while nothing on the ledger could be worked on and the Agent asked for no review: said once.
BODY_STAYS = "body_stays"
# Decision answers again after a decision_silent outage.
DECISION_ANSWERS = "decision_answers"
# The Body's own edges that only inform: the day's phases, and the legs' mode ending by itself.
BODY_FACTS = ("evening", "dusk", "dawn", "movement_ended")
# Any other Body edge that came while a wait_event wait named something else: told when the wait ends.
BODY_EVENT_HELD = "body_event_held"
# What protection did around the Agent's work, and a stance left behind by a change of dimension: told, waking nobody.
PROTECTION_TOOK_BODY, PROTECTION_COULD_NOT_ACT = "body_taken_by_protection", "protection_could_not_act"
PROTECTION_RESULT, STANCE_ENDED = "protection_result", "stance_ended"
PROTECTION_FACTS = (PROTECTION_TOOK_BODY, PROTECTION_COULD_NOT_ACT, PROTECTION_RESULT, STANCE_ENDED)

# How an incoming event claims the Agent, the one table for every place that decides whether it cancels a
# running turn, starts one, or ends a wait. Keys are wake kinds, Body event
# names and work intent kinds; they share one namespace ("death" is the same edge in all three).
REVOKE = "revoke"   # what the turn stands on is gone: it cancels the running turn at once
DECIDE = "decide"   # needs the Agent: it waits for the turn's end, wakes an idle Agent, ends a wait it matches
FACT = "fact"       # informs: it cancels, wakes and ends nothing; the next input reads it from the log
ATTENTION: Mapping[str, str] = {
    # The player's controls, the Body's death or loss, and a recovery that must run before anything else.
    **dict.fromkeys(("quit", "cancel", "pause", "replace_goal", "start", "recovery_reconcile",
                     DEATH, "world_disconnected", "bodyMissing"), REVOKE),
    # A person speaking is heard at once by its own route (session._queued_preemption), not by revocation.
    **dict.fromkeys(("message", "continue", "completion_review", "reflex_fact", "task_boundary",
                     "task_continue", "maintenance", USER_MESSAGE, DIRECT_QUESTION,
                     "respawned", "world_ready", "underAttack", "mobilityBlocked", *KINDS), DECIDE),
    **dict.fromkeys((STEP_ENDED, REVIEW_REQUESTED, BODY_STAYS, DECISION_ANSWERS, BODY_EVENT_HELD, *BODY_FACTS,
                     *PROTECTION_FACTS), FACT),
}
# A Decision outage is useful state for the next request, while the Body's
# fallback choices continue independently.  It does not require an immediate
# Agent decision and therefore rides in the wake log as a fact.
ATTENTION = {**ATTENTION, DECISION_SILENT: FACT}


# Body edges whose reason changes their class: legs that ended because they cannot move have no local way on.
BY_REASON: Mapping[tuple[str, str], str] = {("movement_ended", "cannot_move"): DECIDE}


def attention(name: str, *, subscribed: bool = False, reason: Any = None) -> str:
    """How an event of this name (and, for a Body edge, its reason) claims the Agent. A fact the Agent subscribed
    to (a wait_event wait that names it) needs a decision; a name the table does not know is taken to need one,
    never to revoke."""
    found = BY_REASON.get((name, reason)) or ATTENTION.get(name, DECIDE)
    return DECIDE if found == FACT and subscribed else found


NOTIFICATIONS = frozenset(name for name, how in ATTENTION.items() if how == FACT)
# What may be posted, and the kinds of it that ask for a turn.
POSTABLE = KINDS | NOTIFICATIONS
WAKING = frozenset(name for name in POSTABLE if attention(name) == DECIDE)

FACT_KIND = "need_deviation"
READER = "agent"
# A second cursor per reader: how far the reader had read when its last turn ended.
TURN_ENDED_SUFFIX = ":turn_ended"
# What one input shows of the events: the newest groups, each at most this long. The rest is in the log.
GROUPS_SHOWN = 12
FACT_CHARS = 240

Deviation = Mapping[str, Any]


def event(need_id: str | None, kind: str, fact: Any = None) -> dict[str, Any]:
    """A wake event as the ledger reports it: which need, what kind of deviation, the fact that says it."""
    return {"need_id": need_id, "kind": kind, "fact": fact}


def deviations_between(prev_view: Mapping[str, Any] | None, view: Mapping[str, Any],
                       now: float | None = None, *, source: Callable[..., Sequence[Deviation]] | None = None
                       ) -> list[dict[str, Any]]:
    """The deviations from the previous view to this one, as the ledger reports them
    (ledger.ledger_deviations); an event of an unknown kind is refused rather than guessed at."""
    if source is None:
        from minebot.app.ledger import ledger_deviations as source  # type: ignore[no-redef]
    found = source(prev_view, view, time.monotonic() if now is None else now)
    rows: list[dict[str, Any]] = []
    for row in found or ():
        if not isinstance(row, Mapping) or row.get("kind") not in KINDS:
            continue
        need = row.get("need_id")
        rows.append(event(None if need is None else str(need), str(row["kind"]), row.get("fact")))
    return rows


class EventLog:
    """LogEvent {seq, at, need_id?, kind, fact}, appended and never removed, and a cursor per reader.

    With a path the log is a JSON-lines file beside it and survives a restart; the cursors are kept in a
    small file next to it. Without one it lives in memory."""

    def __init__(self, path: Path | str | None = None, *, writer: FileWriter | None = None) -> None:
        self._lock = threading.Lock()
        # Its file writes, when given: off the event loop (FileWriter); else at once.
        self._writer = writer
        self._events: list[dict[str, Any]] = []
        self._cursors: dict[str, int] = {}
        self.path = None if path is None else Path(path)
        self._cursor_path = None if self.path is None else self.path.with_suffix(self.path.suffix + ".cursor")
        if self.path is not None:
            self._load()

    def _load(self) -> None:
        assert self.path is not None and self._cursor_path is not None
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("seq"), int):
                    self._events.append(row)
        if self._cursor_path.exists():
            try:
                cursors = json.loads(self._cursor_path.read_text(encoding="utf-8"))
            except ValueError:
                cursors = {}
            if isinstance(cursors, dict):
                self._cursors = {str(k): int(v) for k, v in cursors.items() if isinstance(v, int)}

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._events[-1]["seq"] if self._events else 0

    def append(self, need_id: str | None, kind: str, fact: Any = None, *, at: str | None = None) -> dict[str, Any]:
        with self._lock:
            seq = (self._events[-1]["seq"] if self._events else 0) + 1
            row: dict[str, Any] = {"seq": seq, "at": at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                   "need_id": need_id, "kind": kind, "fact": fact}
            if self.path is not None:
                self._write(self._append_line, json.dumps(row, ensure_ascii=False, default=str) + "\n")
                row = json.loads(json.dumps(row, default=str))
            self._events.append(row)
            return dict(row)

    def since(self, seq: int = 0, *, need_id: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        """The events after seq, oldest first, of one need when given; the oldest limit of them when limited."""
        with self._lock:
            rows = [dict(row) for row in self._events if row["seq"] > seq
                    and (need_id is None or row.get("need_id") == need_id)]
        return rows if limit is None else rows[:max(0, int(limit))]

    def cursor(self, reader: str = READER) -> int:
        with self._lock:
            return self._cursors.get(reader, 0)

    def advance(self, seq: int, reader: str = READER) -> None:
        """The reader has read up to seq. A cursor never moves back."""
        with self._lock:
            if seq <= self._cursors.get(reader, 0):
                return
            self._cursors[reader] = seq
            if self._cursor_path is not None:
                self._write(self._write_cursors, json.dumps(self._cursors))

    def _write(self, fn, *args) -> None:
        if self._writer is None:
            fn(*args)
        else:
            self._writer.write(fn, *args)

    def _append_line(self, line: str) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line)

    def _write_cursors(self, text: str) -> None:
        assert self._cursor_path is not None
        self._cursor_path.parent.mkdir(parents=True, exist_ok=True)
        self._cursor_path.write_text(text, encoding="utf-8")


def _brief(fact: Any) -> str:
    text = fact if isinstance(fact, str) else plain(fact)
    return text if len(text) <= FACT_CHARS else text[:FACT_CHARS - 3] + "..."


def event_lines(events: Sequence[Mapping[str, Any]], *, shown: list[int] | None = None) -> list[str]:
    """The events as lines, merged per need and kind: how often, from which sequence to which, the newest fact."""
    groups: dict[tuple[Any, str, Any], list[Mapping[str, Any]]] = {}
    for row in events:
        # Independently scheduled questions have no need id. Their answers
        # cannot replace one another just because they arrived together.
        kind = str(row.get("kind"))
        request = row["seq"] if kind in (THINK_TURN, REVIEW_REQUESTED) else None
        groups.setdefault((row.get("need_id"), kind, request), []).append(row)
    ordered = sorted(groups.values(), key=lambda rows: rows[-1]["seq"])
    hidden = max(0, len(ordered) - GROUPS_SHOWN)
    lines = []
    for rows in ordered[hidden:]:
        if shown is not None:
            shown.extend(row['seq'] for row in rows)
        first, last = rows[0], rows[-1]
        span = f"#{first['seq']}" if len(rows) == 1 else f"#{first['seq']}..#{last['seq']} x{len(rows)}"
        who = last.get("need_id") or ("now" if last.get("kind") == STEP_ENDED else "-")
        fact = "" if last.get("fact") is None else ": " + _brief(last["fact"])
        lines.append(f"- {span} {who} {last.get('kind')}{fact}")
    if hidden:
        lines.insert(0, f"- {hidden} earlier groups are in the log")
    return lines


def pending_reviews(log: EventLog) -> list[dict[str, Any]]:
    """The turns the Agent asked for that have not started yet: each review_requested event with no
    think_turn after it that names its seq, oldest first."""
    rows = log.since(0)
    started = {row["fact"].get("review_seq") for row in rows
               if row.get("kind") == THINK_TURN and isinstance(row.get("fact"), Mapping)}
    return [row for row in rows if row.get("kind") == REVIEW_REQUESTED and row["seq"] not in started]


class WakeChannel:
    """Posts deviations to the log and shows the Agent what it has not read. Thread-safe."""

    def __init__(self, log: EventLog | None = None, reader: str = READER) -> None:
        self.log = log if log is not None else EventLog()
        self.reader = reader
        self._lock = threading.Lock()
        # The newest event a wake was already sent for.
        self._announced = self.log.cursor(reader)

    def post(self, row: Deviation) -> dict[str, Any]:
        """Append one deviation to the log. Whatever the Agent is doing, it is kept."""
        kind = str(row.get("kind") or "")
        if kind not in POSTABLE:
            raise ValueError(f"unknown wake kind: {kind!r}")
        need = row.get("need_id")
        return self.log.append(None if need is None else str(need), kind, row.get("fact"))

    def turn_ended(self) -> None:
        """A turn of the reader's has ended: what it read is now read by a turn that is over (unanswered)."""
        self.log.advance(self.log.cursor(self.reader), self.reader + TURN_ENDED_SUFFIX)

    def unanswered(self, kind: str) -> set[str]:
        """The needs with an event of this kind that no turn which has ended has read."""
        return {str(row["need_id"]) for row in self.log.since(self.log.cursor(self.reader + TURN_ENDED_SUFFIX))
                if row["kind"] == kind and row.get("need_id") is not None}

    def method_reviews(self) -> dict[str, int]:
        """A returned method waits for a turn that read it, or an edit of that particular item."""
        return {str(row["need_id"]): row["fact"]["method_revision"]
                for row in self.log.since(self.log.cursor(self.reader + TURN_ENDED_SUFFIX))
                if row["kind"] == DECISION_CALLED and isinstance(row.get("fact"), Mapping)
                and isinstance(row["fact"].get("method_revision"), int)}

    def unread(self, *, waking_only: bool = False) -> list[dict[str, Any]]:
        rows = self.log.since(self.log.cursor(self.reader))
        return [row for row in rows if row["kind"] in WAKING] if waking_only else rows

    def announce(self) -> dict[str, Any] | None:
        """The fact that wakes the Agent for events no wake was sent for yet; None when there are none.

        One pending wake per root and cause: an event of a need and kind a wake was
        already sent for, still unread, wakes nobody again; the next input reads both. It carries only what turns
        need to route by (the kinds); what happened is read from the log."""
        with self._lock:
            unread = self.log.since(self.log.cursor(self.reader))
            told = {(row.get("need_id"), row["kind"]) for row in unread if row["seq"] <= self._announced}
            fresh = [row for row in unread if row["seq"] > self._announced]
            self._announced = fresh[-1]["seq"] if fresh else self._announced
            fresh = [row for row in fresh if row["kind"] in WAKING and (row.get("need_id"), row["kind"]) not in told]
            if not fresh:
                return None
        kinds = list(dict.fromkeys(str(row["kind"]) for row in fresh))
        return {"kind": FACT_KIND, "activity_id": f"need-deviation-{uuid4().hex[:12]}", "status": "deviation",
                "wake": True, "kinds": kinds, "up_to_seq": fresh[-1]["seq"]}

    def _read(self, events: Sequence[Mapping[str, Any]], shown: list[int] | None = None) -> str:
        cursor = self.log.cursor(self.reader)
        # Do not move the cursor past an independent question hidden by the display cap.
        first = next((i for i, row in enumerate(events) if row["kind"] in (THINK_TURN, REVIEW_REQUESTED)), None)
        if first is not None:
            events = events[:first + GROUPS_SHOWN]
        self.log.advance(events[-1]["seq"], self.reader)
        return f"NEED_EVENTS since #{cursor}:\n" + "\n".join(event_lines(events, shown=shown))

    def take_events(self, *, shown: list[int] | None = None) -> str | None:
        """The events since the cursor, for the input of a turn that starts or the next tool result of one in
        progress; the cursor moves past them."""
        events = self.unread()
        return self._read(events, shown) if events else None


__all__ = ["ATTENTION", "BODY_EVENT_HELD", "BODY_FACTS", "DECIDE", "FACT", "REVOKE", "attention", "STEP_ENDED", "REVIEW_REQUESTED", "BODY_STAYS", "NOTIFICATIONS", "POSTABLE", "WAKING", "EventLog", "WakeChannel", "event",
           "deviations_between", "event_lines", "pending_reviews", "KINDS", "DEVIATIONS", "DECISION_CALLED", "DECISION_SILENT", "DECISION_ANSWERS", "FACT_KIND", "GAP_GREW", "PACE_MISSED",
           "NOTHING_WORKABLE", "RELEVANT_FACT", "RUNNING_LOW", "THINK_TURN", "PLAN_TURN", "DEATH", "USER_MESSAGE", "DIRECT_QUESTION"]
