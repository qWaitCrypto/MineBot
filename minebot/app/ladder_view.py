"""What the Agent reads of its plan ladder each model call.

The ladder is the life profile's ``projects``; the run states come from the
project log.  Plan ends that do not wake the Agent are kept here as notices
and included once in its next request.  This section is the one
place that lists the items: every live item always has a line, shortened
before any is left out, and finished items are named once as off the
ladder.
"""
from __future__ import annotations

import calendar
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any
from uuid import uuid4

from minebot.app import ledger
from minebot.brain.plain_facts import plain
from minebot.app.life_profile import MAX_OPEN_NEEDS, _open_needs, batch_item, body_item, call_item, has_ways, off_ladder

LADDER_SECTION_CHARS = 4000
SHOWN_NOTICES = 8
KEPT_NOTICES = 32
_LINE_CHARS = 300
# Item lines get shorter in steps until the section fits: all full; items
# not walking now short (then the notices go); every item short; id and
# state only.
_INTENT_CHARS, _SHORT_INTENT_CHARS, _WHEN_CHARS = 160, 80, 120
_STATE_WORDS = {"offerable": "offerable", "running": "running", "stalled": "stalled", "completed": "completed",
                "failed": "failed", "put_down": "put down", "stopped_by_agent": "stopped by you",
                "ran_once": "ran once"}
# States whose line says how long ago the item got there and how its last run ended.
_ENDED_STATES = ("stalled", "failed", "put_down", "stopped_by_agent")
# Board rows shown: each running item, and items that ended since
# the Agent's previous turn began (WorkBoard).
SHOWN_BOARD_ROWS = 8
_OUTCOME_WORDS = {"needs_agent": "handed back", "put_down": "put down", "yielded": "taken over by you",
                  "ran_unproven": "ran every step, nothing shows it done"}
_OFF_WORDS = {"completed": "completed", "done_by_you": "done by you",
              "ran_once": "made from one call of yours, it ran once"}


# The phase line of the LADDER section.
_PHASE_RULE = "Only explicit daylight conditions restrict the time of work."
PHASE_WORDS = {
    "day": "PHASE: day in the Overworld. " + _PHASE_RULE,
    "dusk": "PHASE: dusk in the Overworld; night falls at 13000. " + _PHASE_RULE,
    "night": "PHASE: night in the Overworld; day comes at about 23460. " + _PHASE_RULE,
    "nether": "PHASE: the Nether, where there is no day or night. " + _PHASE_RULE,
    "end": "PHASE: the End, where there is no day or night. " + _PHASE_RULE,
}
_BOARD_CHARS = 220


class WorkBoard:
    """Each item's work as the Agent's live context shows it (WORK BOARD in
    LADDER): its state and since when. The rows carry the same facts as the
    events the Agent is sent (completed, failed); the Body's manager writes them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, dict[str, Any]] = {}

    def started(self, item: str, *, at: float | None = None) -> None:
        with self._lock:
            self._rows[item] = {"item": item, "state": "running", "since": time.time() if at is None else at}

    def discard(self, item: str) -> None:
        with self._lock:
            self._rows.pop(item, None)

    def ended(self, item: str, state: str, *, at: float | None = None) -> None:
        """The run ended: completed, failed or put_down (PROJECT_RUN_STATES)."""
        with self._lock:
            row = self._rows.setdefault(item, {"item": item})
            row["since"] = time.time() if at is None else at
            row["state"] = state
            row["ended"] = True

    def rows(self, since: float | None = None) -> list[dict[str, Any]]:
        """Newest first: every item running, and the ones that ended after
        ``since`` (the wall time the Agent's previous turn began)."""
        with self._lock:
            rows = [dict(row) for row in self._rows.values()
                    if not row.get("ended") or since is None or float(row.get("since") or 0) >= since]
        return sorted(rows, key=lambda row: float(row.get("since") or 0), reverse=True)


def board_lines(rows: list[Mapping[str, Any]], now: float) -> list[str]:
    """The WORK BOARD lines: one per item."""
    if not rows:
        return []
    lines = ["WORK BOARD (each item's work: state, since when):"]
    for row in rows[:SHOWN_BOARD_ROWS]:
        state = _STATE_WORDS.get(str(row.get("state")), str(row.get("state")))
        since = row.get("since")
        text = f"- {row.get('item')}: {state}"
        if isinstance(since, (int, float)):
            text += f" {_duration(now - since)}" + ("" if row.get("state") == "running" else " ago")
        lines.append(text.rstrip(".") + ".")
    if len(rows) > SHOWN_BOARD_ROWS:
        lines.append(f"- ... {len(rows) - SHOWN_BOARD_ROWS} more.")
    return lines


class LadderNotices:
    """Plan ends that tell the Agent without waking it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: list[dict[str, Any]] = []
        self._pending_ids: list[str] = []
        self._delivered: list[dict[str, Any]] = []
        # When the previous and the current turn started, on the monotonic
        # clock the Body loop's shot log uses; None before those turns.
        self.last_turn_started: float | None = None
        self.turn_started: float | None = None
        # The same two moments on the wall clock, for how long the Body
        # worked since the previous turn began.
        self.last_turn_wall: float | None = None
        self.turn_wall: float | None = None

    def add(self, fact: Mapping[str, Any]) -> str:
        with self._lock:
            self._pending.append({"at": time.time(), **notice_fields(fact)})
            del self._pending[:-KEPT_NOTICES]
            self._pending_ids.append('notice-' + uuid4().hex)
            del self._pending_ids[:-KEPT_NOTICES]
            return self._pending_ids[-1]

    def take(self, *, shown: list[str] | None = None) -> list[dict[str, Any]]:
        """The notices for the turn that is starting; they stay shown until the next one."""
        with self._lock:
            self._delivered, self._pending = self._pending, []
            if shown is not None:
                shown.extend(self._pending_ids)
            self._pending_ids.clear()
            self.last_turn_started, self.turn_started = self.turn_started, time.monotonic()
            self.last_turn_wall, self.turn_wall = self.turn_wall, time.time()
            return list(self._delivered)

    def preview(self) -> tuple[list[str], str]:
        """A mid-turn request can see pending ends before the next turn opens."""
        with self._lock:
            rows = self._pending[-SHOWN_NOTICES:]
            ids = self._pending_ids[-SHOWN_NOTICES:]
        now = time.time()
        return ids, "\n".join(_notice_line(row, now) for row in reversed(rows))

    def acknowledge(self, ids: list[str]) -> list[str]:
        """Retire exactly the entries carried by this request, even if more arrived."""
        with self._lock:
            seen = [key for key in ids if key in self._pending_ids]
            for key in seen:
                self._pending.pop(self._pending_ids.index(key))
                self._pending_ids.remove(key)
            return seen

    def since_last_turn(self) -> list[dict[str, Any]]:
        """Newest first: those handed over at this turn's start and any since."""
        with self._lock:
            return list(reversed(self._delivered + self._pending))


def notice_fields(fact: Mapping[str, Any]) -> dict[str, Any]:
    """The four things a notice says: which item, how it ended, why, the Body at the end."""
    ended = fact.get("ended") if isinstance(fact.get("ended"), Mapping) else {}
    protection = fact.get("kind") == "protection"
    tool = fact.get("tool")
    out: dict[str, Any] = {"item": (f"protection:{tool}" if protection and tool else
                                     fact.get("item") or fact.get("project") or fact.get("activity_id")),
                           "result": ended.get("outcome") or fact.get("status")}
    reason = ended.get("reason") or fact.get("reason") or fact.get("error")
    if reason:
        out["reason"] = str(reason)[:300]
    if fact.get("status") == "step_reported":
        out["result"] = "step_reported"
        out["step"] = {key: fact[key] for key in ("node", "tool", "result") if key in fact}
    # The Body at the end and what the run changed.
    for key in ("position", "dimension", "inventory_counts", "inventory_change", "stopped_at", "reported_steps",
                "duration_s"):
        if key in ended:
            out[key] = ended[key]
    if protection:
        if tool:
            out["tool"] = tool
        if fact.get("reason"):
            out["reason"] = str(fact["reason"])[:300]
        for key in ("position", "health_before", "health_after"):
            if key in fact:
                out[key] = fact[key]
    missing = fact.get("missing_facts")
    if isinstance(missing, list) and missing:
        out["missing_facts"] = missing
    if fact.get("off_ladder"):
        out["off_ladder"] = fact["off_ladder"]
    # Who started the action (provenance): one of the Agent's entries, its call, or the Body's own.
    for key in ("started_by", "written_at", "started_by_words"):
        if fact.get(key):
            out[key] = fact[key]
    if fact.get("activity_id"):
        out["activity_id"] = fact["activity_id"]
    return out


def notices_message(notices: list[Mapping[str, Any]]) -> str:
    """One line at the start of a turn, newest first: how the work of each named item ended, said plainly
    (plain_facts.plain). The ends of work no item names (a plan protection took the Body from, a plan
    with no ladder item) are counted by result: there is nothing of the Agent's in them to settle."""
    rows = [{key: value for key, value in notice.items() if key != "at"} for notice in reversed(notices)]
    named = [row for row in rows if row.get("item") and row.get("item") != row.get("activity_id")]
    unnamed = Counter(str(row.get("result")) for row in rows
                      if not row.get("item") or row.get("item") == row.get("activity_id"))
    parts = [f"{row['item']}: " + plain({key: value for key, value in row.items() if key != "item"})
             for row in named]
    if unnamed:
        parts.append(f"{sum(unnamed.values())} ends of work no item names: "
                     + ", ".join(f"{result} x{count}" for result, count in unnamed.most_common()))
    return (f"NOTICES ({len(rows)} plan ends since your last turn, newest first; they did not wake you): "
            + " | ".join(parts))


def ladder_section(record: Mapping[str, Any], state_of: Callable[[Mapping[str, Any]], Mapping[str, Any]],
                   *, timeline: Mapping[str, Any] | None = None, notices: list[Mapping[str, Any]] = (),
                   now: float | None = None,
                   account_of: Callable[[str], Mapping[str, Any]] | None = None,
                   board: list[Mapping[str, Any]] = (), phase: str | None = None,
                   activity: Mapping[str, Any] | None = None,
                   marks_of: Callable[[str], Mapping[str, Any]] | None = None,
                   needs: list[Mapping[str, Any]] | None = None,
                   place_words: Callable[[str], str] | None = None) -> str:
    """The LADDER section; ``board`` is WorkBoard.rows(), said as the WORK BOARD;
    ``phase`` is the phase the Body is in (reflex_question.phase_of), said after the head.
    ``needs`` is the ledger on the Body's newest frame (ledger.needs_view): each item that is a need
    is said by ledger.need_line, its gap, whether it can be worked on now or why not, and its last tries.
    Before the Body's first frame there is none, and the items are said from the project log.
    ``place_words`` says where an item's place is (home_view.place_words)."""
    now = time.time() if now is None else now
    profile = record.get("profile") or {}
    by_need = {str(need.get("id")): need for need in needs or () if isinstance(need, Mapping)}
    head = ("LADDER (your needs, in your order: each with its gap, whether the Body can work on it now or why "
            "not, and its last tries):" if by_need else
            "LADDER (your plan, in order; states are the Body's own record):")
    if phase in PHASE_WORDS:
        head += "\n" + PHASE_WORDS[phase]
    items: list[tuple[Mapping[str, Any], Mapping[str, Any] | None]] = []
    finished: list[str] = []
    for item in profile.get("projects") or []:
        if by_need and call_item(item):
            continue  # a step, not a need: BODY TIMELINE says the Agent's call that runs or waits
        run = state_of(item) if has_ways(item) or batch_item(item) else None
        if activity is not None:
            key = str(item.get("id"))
            revision = (marks_of(key) or {}).get("method_revision") if marks_of else None
            label, after = ledger.attempt_state((run or {}).get("state", "offerable"), activity.get(key), revision)
            if run is not None:
                run = {**run, "state": label}
            # Never carry an old frame's eligibility across a handoff or a rewrite.
            if key in by_need:
                state = by_need[key].get("state") or {}
                if state.get("method_revision") != revision:
                    del by_need[key]
                elif (state.get("attempt", label) != label
                      or bool(state.get("running")) != (label == "running")
                      or bool((state.get("run_account") or {}).get("resume_after")) != bool(after)):
                    by_need[key] = {**by_need[key], "state": {
                        **state, "attempt": label, "run_account": None, "workable": False,
                        "not_workable_because": ("Suspended. Resume eligibility being checked." if after
                            else ledger._STATE_WORDS.get(label, "Activity changed. Awaiting a fresh reading."))}}
        why = off_ladder(item, run or {})
        if why is None:
            if run is not None and account_of is not None:
                run = {**run, "account": account_of(str(item.get("id")))}
            items.append((item, run))
        else:
            finished.append(f"{item.get('id')} ({_OFF_WORDS.get(why, why)})")
    if activity is not None:
        # A started row is history, not independent proof that work continues.
        # The corresponding ladder entry already gives the live lifecycle.
        shown = {str(item.get("id")) for item, run in items if run or str(item.get("id")) in by_need}
        board = [row for row in board if row.get("state") != "running" or row.get("item") not in shown]
        board = [{**row, "state": (activity.get(row.get("item")) or {}).get("status", "unsettled")}
                 if row.get("state") == "running" else row for row in board]
    tail = []
    # An empty plan or one made entirely of calls has no ledger at all.
    active = [item for item, _ in items if item.get("status", "active") == "active"
              and not call_item(item) and not body_item(item)]
    programmed = sum(bool(item.get("program")) for item in active)
    delegated = sum(bool(item.get("decision_calls")) for item in active)
    if needs is not None or not programmed:
        used = _open_needs(item for item, _ in items)
        head += (f"\nActive needs: {used} of {MAX_OPEN_NEEDS} slots used. "
                 f"Programs attached to {programmed} of {len(active)} listed active needs.")
        if delegated:
            head += f" Decision chooses among authorized calls for {delegated} active needs."
        elif not programmed:
            head += (" Use update_life_project with intent, measure and rules with calls for open work, "
                     "or a program or template for a fixed method.")
    if finished:
        # Until the Agent's next write drops them; every one is named.
        tail.append(f"- off the ladder now: {', '.join(finished)}. read_life lists finished items; "
                    "writing one's id again (standing, if it should repeat) brings it back.")
    rules = profile.get("rules") or []
    if rules:
        tail.append(f"- rules: {len(rules)} standing rules (see read_life).")
    if timeline:
        tail.append("BODY TIMELINE: " + _timeline(timeline, now))
    notice_lines = [_notice_line(notice, now) for notice in notices[:SHOWN_NOTICES]]
    omitted = max(0, len(notices) - SHOWN_NOTICES)

    def line(item: Mapping[str, Any], run: Mapping[str, Any] | None, detail: int) -> str:
        need = by_need.get(str(item.get("id")))
        place = ""
        if item.get("place") and detail < 3:
            place = " Place: " + (place_words(str(item["place"])) if place_words is not None
                                  else f"“{item['place']}”") + "."
        # The Agent's own reason survives a failed method. It never enters Decision's options.
        reason = " Why: " + _cut(str(item["why"]), _SHORT_INTENT_CHARS if detail else _INTENT_CHARS) if detail < 2 and item.get("why") else ""
        if need is None:
            return _item_line(item, run, now, detail) + reason + place
        skills = [str(name) for name in item.get("skills") or ()]
        return ledger.need_line(need, detail, now=now) + reason + (" Skills: " + ", ".join(skills) + "."
                                                 if skills and detail < 3 else "") + place

    def render(detail: int) -> str:
        lines = [head, *(line(item, run, detail) for item, run in items), *tail,
                 *board_lines(list(board), now)]
        return "\n".join(lines + _notice_block(notices, notice_lines, omitted))

    # No item is ever left out: lines of items not walking now get short,
    # then the notices go (the turn's NOTICES message has them all), then
    # every line gets short, then only ids and states are left.
    for detail in (0, 1):
        text = render(detail)
        if len(text) <= LADDER_SECTION_CHARS:
            return text
    while notice_lines:
        notice_lines.pop()
        omitted += 1
        text = render(1)
        if len(text) <= LADDER_SECTION_CHARS:
            return text
    for detail in (2, 3):
        text = render(detail)
        if len(text) <= LADDER_SECTION_CHARS:
            return text
    return text


def _item_line(item: Mapping[str, Any], run: Mapping[str, Any] | None, now: float, detail: int = 0) -> str:
    """One item: its state, what it is, when it fits, and the Body's record of its last run.

    The intent and when are the Agent's own words and are cut first; the
    Body's record stays whole while the item walks.
    """
    maturity = "walk" if has_ways(item) else "look" if item.get("when") or item.get(
        "area") else "think"
    status = str(item.get("status") or "active")
    walking = status == "active" and run is not None
    short = detail >= 2 or (detail == 1 and not walking)
    words = [f"{item.get('id')} [{maturity}]"]
    if detail < 3 and item.get("intent"):
        words[0] += " " + _cut(str(item["intent"]), _SHORT_INTENT_CHARS if short else _INTENT_CHARS)
    if item.get("when") and not short:
        when = _cut(str(item["when"]).rstrip("."), _WHEN_CHARS)
        words.append(f"Fits when {when}" + ("" if when.endswith("\u2026") else "."))
    prefix = "- "
    if status != "active":
        prefix += f"{status} by you: "
    elif run is not None:
        state = str(run.get("state") or "offerable")
        since = _at(run.get("since"))
        if state == "running" and since is not None:
            prefix += f"running {_duration(now - since)}: "
        elif state in _ENDED_STATES and since is not None:
            prefix += f"{_STATE_WORDS[state]} {_duration(now - since)} ago: "
        else:
            prefix += f"{_STATE_WORDS.get(state, state)}: "
        last = run.get("last_result")
        if isinstance(last, Mapping) and state != "running" and detail < 3:
            text = "Last: " + _outcome_words(last, brief=short)
            if state == "stopped_by_agent":
                text += "; it waits until you change it"
            elif state == "stalled":
                # A stall is a fact on the need; it stays open and comes back as the frames say.
                stall = last.get("stalled") if isinstance(last.get("stalled"), Mapping) else {}
                if stall.get("said") and not short:
                    text += ". " + _cut(str(stall["said"]), _BOARD_CHARS).rstrip(".")
            elif state == "completed":
                text += "; it stays until you mark it done, change it or remove it"
            words.append(text + ".")
        account = _account_words(run.get("account"), brief=short) if detail < 3 else None
        if account:
            words.append(account)
    skills = [str(name) for name in item.get("skills") or ()]
    if skills and detail < 3:
        # The Skills mounted on this item.
        words.append("skills: " + ", ".join(skills))
    if batch_item(item):
        words.append("(one batch)")
    elif item.get("standing"):
        words.append("(standing)")
    return prefix + " ".join(words)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "\u2026"


def _outcome_words(row: Mapping[str, Any], *, brief: bool = False) -> str:
    """How a run ended in the row's own facts: the outcome, the step it stopped on or
    the steps it reported, and what changed in the inventory."""
    text = str(row.get("outcome") or row.get("result"))
    stopped = row.get("stopped_at") if isinstance(row.get("stopped_at"), Mapping) else row.get("step")
    if isinstance(stopped, Mapping):
        text += " at " + _step_text(stopped)
    elif row.get("reason"):
        text += f" ({str(row['reason'])[:120]})"
    steps = [step for step in row.get("reported_steps") or [] if isinstance(step, Mapping)]
    if steps:
        text += f" with {len(steps)} reported step{'' if len(steps) == 1 else 's'}"
        if not brief:
            text += " (" + "; ".join(_step_text(step) for step in steps[:3]) + ")"
    change = row.get("inventory_change")
    if isinstance(change, Mapping) and not brief:
        text += "; inventory " + (_change_text(change) if change else "unchanged")
    return text


def _account_words(account: Any, *, brief: bool = False) -> str | None:
    """The item's account over all its runs, once it has run twice."""
    if not isinstance(account, Mapping) or int(account.get("runs") or 0) < 2:
        return None
    outcomes = sorted((account.get("outcomes") or {}).items(), key=lambda pair: (-pair[1], pair[0]))
    text = (f"{account['runs']} runs, {_duration(float(account.get('seconds') or 0))}: "
            + ", ".join(f"{count} {_OUTCOME_WORDS.get(name, name)}" for name, count in outcomes))
    if not brief:
        same = account.get("same_end_twice")
        if isinstance(same, Mapping):
            cause = _step_text(same) if same.get("node") is not None or same.get("tool") else str(same.get("reason"))[:120]
            text += f"; the last two ended at the same step for the same reason ({cause})"
        rewrites = int(account.get("rewrites") or 0)
        if rewrites:
            text += f"; rewritten {rewrites} time{'' if rewrites == 1 else 's'}"
    return text + "."


def _step_text(step: Mapping[str, Any]) -> str:
    """Where a run stopped: the node of an old log's tree, if any, and the call and its cause."""
    text = " ".join(str(part) for part in (step.get("node"), step.get("tool")) if part is not None)
    cause = step.get("result")
    if isinstance(cause, Mapping):  # a step_reported notice carries the call's whole result
        cause = cause.get("reason")
    cause = cause or step.get("why")
    return text + (f": {str(cause)[:120]}" if cause else "")


def _change_text(change: Mapping[str, Any], shown: int = 6) -> str:
    parts = [f"{count:+d} {name}" for name, count in change.items() if isinstance(count, int)]
    return ", ".join(parts[:shown]) + (f" and {len(parts) - shown} more" if len(parts) > shown else "")


def _timeline(timeline: Mapping[str, Any], now: float) -> str:
    return _timeline_state(timeline, now) + _timeline_since_turn(timeline, now) + _timeline_turns(timeline)


def _timeline_state(timeline: Mapping[str, Any], now: float) -> str:
    busy = timeline.get("busy_since")
    if isinstance(busy, (int, float)):
        return (f"busy since {time.strftime('%H:%M:%S', time.localtime(busy))} "
                f"({_duration(now - busy)}, {int(timeline.get('runs') or 0)} runs); idle 0s.")
    idle = timeline.get("idle_since")
    if isinstance(idle, (int, float)):
        return f"idle since {time.strftime('%H:%M:%S', time.localtime(idle))} ({_duration(now - idle)})."
    return "unknown."


def _timeline_since_turn(timeline: Mapping[str, Any], now: float) -> str:
    """How long the work handed over at the previous turn kept the Body going."""
    since, worked = timeline.get("since_turn"), timeline.get("worked_since_turn")
    if not isinstance(since, (int, float)) or not isinstance(worked, (int, float)) or now <= since:
        return ""
    span = now - since
    worked = min(float(worked), span)
    return (f" Since your previous turn began {_duration(span)} ago, your programs held the Body for {_duration(worked)}.")


def _timeline_turns(timeline: Mapping[str, Any]) -> str:
    turn = timeline.get("turn_median_s")
    if not isinstance(turn, (int, float)):
        return ""
    return f" Your recent turns took a median of {_duration(turn)}."


def _notice_block(notices: list[Mapping[str, Any]], lines: list[str], omitted: int) -> list[str]:
    if not notices:
        return []
    block = [f"NOTICES since your last turn: {len(notices)} (newest first):", *lines]
    if omitted:
        block.append(f"- ... {omitted} earlier notices not shown.")
    return block


def _notice_line(notice: Mapping[str, Any], now: float) -> str:
    at = notice.get("at")
    ago = f"{_duration(now - at)} ago" if isinstance(at, (int, float)) else ""
    # Who started it goes before the outcome, which a long line cuts.
    source = f" ({notice['started_by_words']})" if notice.get("started_by_words") else ""
    text = f"- {ago}: {notice.get('item')}{source} {_outcome_words(notice)}"
    if notice.get("off_ladder"):
        text += "; off your ladder now"
    return text if len(text) <= _LINE_CHARS else text[:_LINE_CHARS - 3].rstrip() + "..."


def _at(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(calendar.timegm(time.strptime(value, "%Y-%m-%dT%H:%M:%SZ")))
        except ValueError:
            return None
    return None


def _duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"


_SHOOTERS = (("decision", "by Decision on its own (protective shots; no call, plan or rule of yours asked for them)"),
             ("rule", "by Decision carrying out your rules"),
             ("you", "by your own calls and plans"))


def _by_target(shots: list[Mapping[str, Any]]) -> str:
    counts: dict[str, list[int]] = {}
    for shot in shots:
        name = str(shot.get("target_type") or "unknown").removeprefix("minecraft:").replace("_", " ")
        pair = counts.setdefault(name, [0, 0])
        pair[0] += 1
        pair[1] += 1 if shot.get("hit") else 0
    ordered = sorted(counts.items(), key=lambda item: (-item[1][0], item[0]))
    return ", ".join(f"{name} {shots} ({hits} hit)" for name, (shots, hits) in ordered)


def shots_section(log: list[Mapping[str, Any]], *, since: float | None = None) -> str | None:
    """Who loosed the Body's arrows and at what, this session and since the
    Agent's last turn.  The Agent saw only the latest shot, so the many arrows
    Decision put into a flying dragon reached it as a falling arrow count.  Facts only."""
    if not log:
        return None
    lines = [f"SHOTS (arrows the Body loosed this session, kept across deaths): {len(log)}."]
    for key, words in _SHOOTERS:
        mine = [shot for shot in log if shot.get("by", "you") == key]
        if mine:
            lines.append(f"- {words}: {len(mine)}: {_by_target(mine)}.")
    if since is not None:
        recent = [shot for shot in log if isinstance(shot.get("released"), (int, float)) and shot["released"] >= since]
        if not recent:
            lines.append("- since your last turn: none.")
        for key, _ in _SHOOTERS:
            mine = [shot for shot in recent if shot.get("by", "you") == key]
            if mine:
                who = {"decision": "Decision on its own", "rule": "Decision for your rules", "you": "you"}[key]
                lines.append(f"- since your last turn, {who}: {len(mine)}: {_by_target(mine)}.")
    return "\n".join(lines)


__all__ = ["LADDER_SECTION_CHARS", "LadderNotices", "WorkBoard", "board_lines", "ladder_section", "notice_fields", "notices_message",
           "shots_section"]
