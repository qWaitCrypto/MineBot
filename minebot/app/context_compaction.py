"""Threshold compaction of the model input for SDK-kernel runs.

The model reads the whole conversation, which only ever grows at its end, so
every request repeats the previous one as a prefix and provider prompt caches
hit. A window that slides on each request moves the start of that prefix and
makes every request a full cache write.

When the estimated request reaches the threshold (128k tokens by default), the
older part is replaced once by a summary. The result is again a stable prefix
until the next compaction. The stored conversation is not rewritten: this is a
view, and the archive tools still read the original turns.

What stands before the history (notes restored from an earlier process, Skill
messages, what the player said, earlier summaries) is the head. A compaction
only appends to it: the head the previous request began with, then what the
player said in the summarised part, then the new summary, then the kept tail.
The head is never reordered, so the request after a compaction still repeats
the previous one up to the end of the head. Only when the head alone grows past
its limit are its notes folded into one summary, which moves the prefix once.

Skills mounted on ladder items are conversation messages
(``skill_mounts.py``). They are never summarised: when a compaction removes a
still-mounted Skill's message, or the session window no longer holds it, the
same message is shown again right after the summary (or at the start of the
view), and that set is kept until the next boundary so the prefix stays stable.

A compaction is also the one point where the view drops what no longer holds:
the message of a Skill nothing holds any more leaves the head and the tail,
and only the Skills mounted now are shown after the summary. Between two
compactions every request repeats the one before it.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from minebot.brain.context import HARNESS_FACT_PREFIX, SKILL_MOUNTED_PREFIX, is_skill_mount_text

DEFAULT_COMPACT_THRESHOLD_TOKENS = 150_000
# Recent items kept verbatim so the model continues from real tool results.
DEFAULT_TAIL_CHARS = 24_000
# Longest a summary request may take before the attempt is dropped.
SUMMARY_TIMEOUT_S = 120.0
# The summary starts in the background at this share of the threshold, so it is
# usually ready before a request reaches the threshold itself.
START_FRACTION = 0.85
# After a failed or late summary, the next attempt waits this long.
RETRY_AFTER_S = 60.0
# A summary task still not done this long after its time limit is dropped.
PENDING_GRACE_S = 30.0
# Rough characters per token before a provider has reported real usage.
CHARS_PER_TOKEN = 3.0
# Tool definitions are not visible to the estimator before the first usage.
UNSEEN_STATIC_TOKENS = 16_000
TRANSCRIPT_FIELD_CHARS = 4_000
# The head is folded into one summary once it alone passes this size (or a
# quarter of the threshold, if that is less): it must not crowd out the history.
HEAD_FOLD_CHARS = 64_000
# Largest single item sent to the model. Projected tool results stay well under
# it; only a producer that skipped projection reaches it.
MAX_ITEM_CHARS = 32_000
SUMMARY_HEADER = "CONVERSATION_SUMMARY (historical, not a new request):"
# How the line bound_item leaves behind a cut starts and reads.
CUT_NOTE_START = "...["
CUT_NOTE_TEXT = "characters omitted: this message was larger than one message may be."
# How a summary cut at MAX_ITEM_CHARS says so; a stored summary that already says it is not cut again.
SUMMARY_CUT_TEXT = "further characters of this summary omitted"

# Written for an agent that lives in a Minecraft world, not one that edits a
# repository. What it loses when history is cut is where things are, what the
# world already taught it, and what it has really built: none of that can be
# read back from a file. What it does not need is a copy of anything it is
# handed fresh with every request.
SUMMARY_INSTRUCTIONS = """\
You are writing the memory an agent playing Minecraft through a body will continue from. The older part of \
its conversation is about to be removed and replaced by what you write. Do not act, do not call tools, do not \
address the player. Write the notes; nothing else.

The next request also contains a live context block: the current goal and task/checkpoint state, position, \
health, hunger, inventory, plan, and any work still running. Do not copy those live values. A number from the \
old conversation that the agent will see live (an item count, a position, a health value) is stale the moment \
you write it and must be left out. Keep player goals and constraints only when they are not represented by \
that live context.

Keep what cannot be looked up again without redoing work. Use these headings, in this order, and leave a \
heading out when there is nothing true to put under it.

PLACES
One line per place worth returning to, in exactly this form: - name @ x,y,z [overworld, the_nether or \
the_end]: what is there and how it was learned, in at most 200 characters. The build site, placed \
workstations, chests and beds, resource spots with the kind found, cave or mine entrances, a death spot with \
what was dropped. Exact integers as they appeared; a place the agent only guessed at says guessed. These \
lines move into the agent's place book, which the live context shows every turn.

STORED AND PLACED
What was left on the ground and where; what a chest or furnace holds is in the place book, not here. What \
has been built so far, as observed facts: which parts stand, of what material, from which corner to which corner, and which parts were \
verified by reading the world rather than assumed from a successful tool call. What is known to be missing \
from the build.

HOW THIS WORLD AND BODY BEHAVE
What the agent found out by trying: an approach that failed and the reason given, a target that could not \
be reached and why, a tool that broke, a tool call whose \
arguments had to be a particular way, a kind of request that works better in one call than in several. \
One line each. These keep the agent from paying for the same lesson twice, so prefer them over narrative.

DECISIONS
Attribute explicit constraints to the player and preserve their scope and release conditions. \
Keep the agent's choices separate, with the situation they addressed, the result and any open question. \
An earlier tactic or self-imposed limit remains revisable. Keep outstanding promises.

WHERE THINGS STAND
In a few lines: what was being worked on when these notes were written, what the last finished step really \
achieved, and the next step the agent intended. If the conversation ends with work the agent started and \
whose result had not arrived, say so with its id.

Rules.
Facts are dated by order, not by clock: when two observations disagree, the later one wins and the earlier \
is dropped, not listed beside it.
State how each fact is known when it matters: seen in a tool result, told by the player, or assumed.
Animals, monsters and dropped items move or vanish; mention one only if it mattered and say it may be gone.
Leave out polling, repeated status reads, pathfinding detail, tool output that only confirmed what was \
expected, and the agent's own commentary.
If EARLIER_NOTES is given, the agent keeps reading them right before yours: write only what the newer \
conversation adds, and state as a correction any fact in them it overturned. Do not repeat them.
If PREVIOUS_SUMMARY is given, these notes replace it: carry forward what is still true, correct what the \
newer conversation overturned, and drop what no longer matters. Do not append a second set of notes.
Keep the headings and the PLACES line form above as written, in English, with the dimension as overworld, \
the_nether or the_end; write the rest in the language the player uses. Be brief: a line per fact, no \
introduction, no closing remark.\
"""

Summarize = Callable[[str, str], Awaitable[str]]


def item_fingerprint(item: Any) -> str:
    return hashlib.sha256(
        json.dumps(item, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:24]


def _chars(items: list[Any]) -> int:
    return sum(len(json.dumps(item, ensure_ascii=False, default=str)) for item in items)


def _field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _is_user(item: Any) -> bool:
    return _field(item, "role") == "user"


def _is_skill_item(item: Any) -> bool:
    return _is_user(item) and is_skill_mount_text(_field(item, "content"))


def _skill_items(texts: tuple[str, ...]) -> list[dict[str, str]]:
    return [{"role": "user", "content": text} for text in texts]


def single_delivery(items: list[Any]) -> list[Any]:
    """Project only exact duplicates. Recompute after compaction so a sole copy survives."""
    skills = set()
    reports: dict[str, set[str]] = {}
    inventories: dict[str, str] = {}
    view = list(items)
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if item.get("type") == "function_call_output":
            output = item.get("output")
            if not isinstance(output, str) or ("skill_loaded" not in output[:100]
                                              and "REFLEX_RESULT: program_id:" not in output
                                              and not ("program_completed" in output[:100] and "inventory_counts" in output)):
                continue
            try:
                value = json.loads(output) if output.startswith('{"') else ast.literal_eval(output)
            except (SyntaxError, ValueError, RecursionError):
                continue
            summary = value.get("summary") if isinstance(value, dict) else None
            if not isinstance(summary, dict):
                continue
            # Inline surveys often carry an entire identical bag for every map.
            # Anchor to the first retained receipt, never to an earlier projection.
            facts = summary.get("goal_facts")
            pid = summary.get("program_id")
            if value.get("reason") == "program_completed" and isinstance(facts, dict) and isinstance(pid, str):
                counts = facts.get("inventory_counts")
                if isinstance(counts, dict) and len(counts) >= 8 and "inventory_same_as" not in facts:
                    key = repr(counts)
                    anchor = inventories.setdefault(key, pid)
                    if anchor != pid:
                        facts.pop("inventory_counts")
                        facts["inventory_same_as"] = anchor
                        shown = json.dumps(value, ensure_ascii=False) if output.startswith('{"') else repr(value)
                        view[i] = {**item, "output": shown}
            if value.get("reason") == "skill_loaded" and isinstance(summary.get("instructions"), str):
                skills.add(summary["instructions"].strip())
            if not isinstance(summary.get("results"), list):
                continue
            for result in summary["results"]:
                if not isinstance(result, str) or not result.startswith("REFLEX_RESULT: program_id: "):
                    continue
                pid, _, fields = result.removeprefix("REFLEX_RESULT: program_id: ").partition("; ")
                _, marker, body = fields.partition("program.reports: ")
                if marker:
                    try:
                        _, end = json.JSONDecoder().raw_decode(body)
                    except (ValueError, RecursionError):
                        continue
                    reports.setdefault(pid, set()).add(body[:end])
            continue
        text = item.get("content")
        if not isinstance(text, str):
            continue
        if _is_skill_item(item) and text.startswith(SKILL_MOUNTED_PREFIX):
            header, _, body = text.partition("\n")
            if body.strip() in skills:
                view[i] = {**item, "content": header + "\nUse the identical instructions above."}
            skills.add(body.strip())
        if not reports or not text.startswith("CURRENT_CONTEXT:") or "BACKGROUND_WORK: " not in text:
            continue
        for line in text.splitlines():
            if not line.startswith("BACKGROUND_WORK: ") or '"finished"' not in line:
                continue
            try:
                work = json.loads(line[17:])
            except ValueError:
                continue
            changed = False
            if not isinstance(work, dict) or not isinstance(work.get("finished"), dict):
                continue
            for row in work["finished"].get("results", []):
                program = (row.get("result") or {}).get("program") or {}
                if not isinstance(program, dict) or not program.get("reports") or not row.get("program_id"):
                    continue
                blob = json.dumps(program["reports"], ensure_ascii=False, separators=(",", ":"))
                if blob in reports.get(row["program_id"], ()):
                    del program["reports"]
                    changed = True
            if changed:
                rendered = json.dumps(work, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                view[i] = {**item, "content": text.replace(line, "BACKGROUND_WORK: " + rendered, 1)}
    return view


def _not_shown(mounted: list[str], items: list[Any]) -> tuple[str, ...]:
    """Mounted Skill messages that none of ``items`` carries word for word."""
    shown = {_field(item, "content") for item in items if _is_skill_item(item)}
    return tuple(text for text in mounted if text not in shown)


def _summary_item(text: str) -> dict[str, str]:
    return {"role": "user", "content": f"{SUMMARY_HEADER}\n{text}"}


def _summaries(items: tuple[Any, ...] | list[Any]) -> list[str]:
    """The notes the summary items among ``items`` carry, in order."""
    return [_field(item, "content")[len(SUMMARY_HEADER) + 1:] for item in items if _is_summary(item)]


def _is_summary(item: Any) -> bool:
    content = _field(item, "content")
    return _is_user(item) and isinstance(content, str) and content.startswith(SUMMARY_HEADER)


def _transcript(items: list[Any]) -> str:
    """Items as JSON with oversized fields cut; the archive keeps the originals."""

    def shorten(value: Any) -> Any:
        if isinstance(value, str) and len(value) > TRANSCRIPT_FIELD_CHARS:
            return value[:TRANSCRIPT_FIELD_CHARS] + f"...[{len(value) - TRANSCRIPT_FIELD_CHARS} chars omitted]"
        if isinstance(value, dict):
            return {key: shorten(inner) for key, inner in value.items() if key != "encrypted_content"}
        if isinstance(value, list):
            return [shorten(inner) for inner in value]
        return value

    return json.dumps([shorten(item) for item in items], ensure_ascii=False, default=str)


def bound_item(item: Any, limit_chars: int = MAX_ITEM_CHARS) -> tuple[Any, int]:
    """One conversation item with any oversized text cut; returns it and the chars removed.

    Every producer is expected to hand the model a projected result. This is
    the last line behind them: one item that slipped through must not become
    the whole request. The cut is a pure function of the item, so the same
    item is cut the same way on every request and the prefix stays stable.
    """
    if limit_chars <= 0 or not isinstance(item, dict) or _chars([item]) <= limit_chars:
        return item, 0
    removed = 0
    # A tool's result can be read again more narrowly; a harness message (a wake fact, the turn's input) cannot.
    again = (" Read the source again with a narrower request if the rest is needed."
             if item.get("type") == "function_call_output" else "")

    def cut(value: Any) -> Any:
        nonlocal removed
        if isinstance(value, str) and len(value) > limit_chars:
            removed += len(value) - limit_chars
            return value[:limit_chars] + (
                f"\n{CUT_NOTE_START}{len(value) - limit_chars} {CUT_NOTE_TEXT}{again}]"
            )
        if isinstance(value, dict):
            return {key: cut(inner) for key, inner in value.items()}
        if isinstance(value, list):
            return [cut(inner) for inner in value]
        return value

    bounded = cut(item)
    return (bounded, removed) if removed else (item, 0)


def _bounded_summary(text: str) -> str:
    """A summary as the view shows it: past MAX_ITEM_CHARS, cut with a line that says so."""
    if len(text) <= MAX_ITEM_CHARS or SUMMARY_CUT_TEXT in text[MAX_ITEM_CHARS:]:
        return text
    return text[:MAX_ITEM_CHARS] + f"\n[{len(text) - MAX_ITEM_CHARS} {SUMMARY_CUT_TEXT}]"


MountedSkills = Callable[[], list[str]]


@dataclass(frozen=True)
class _Pending:
    """A summary being written of the items before the one with fingerprint ``anchor``."""

    task: asyncio.Task[str]
    anchor: str
    summarized_items: int
    started: float
    # The summary replaces the head's notes instead of following them.
    fold: bool = False


class ConversationCompactor:
    """Keeps one compaction boundary and renders the stable view behind it."""

    def __init__(
        self,
        *,
        summarize: Summarize,
        emit: Callable[..., None] = lambda *args, **kwargs: None,
        threshold_tokens: int = DEFAULT_COMPACT_THRESHOLD_TOKENS,
        tail_chars: int = DEFAULT_TAIL_CHARS,
        mounted_skills: MountedSkills | None = None,
        summary_timeout_s: float = SUMMARY_TIMEOUT_S,
        retry_after_s: float = RETRY_AFTER_S,
    ) -> None:
        self.summarize = summarize
        self.summary_timeout_s = float(summary_timeout_s)
        self.retry_after_s = float(retry_after_s)
        self._pending: _Pending | None = None
        self._retry_at = 0.0
        self.emit = emit
        # The mount messages of the Skills mounted now, in first-mount order.
        self.mounted_skills: MountedSkills = mounted_skills or (lambda: [])
        # Without a compaction: (first visible item, Skill messages it lacks).
        self._window_skills: tuple[str, tuple[str, ...]] | None = None
        # Zero keeps the whole conversation and never summarizes.
        self.threshold_tokens = max(0, int(threshold_tokens))
        self.start_tokens = int(self.threshold_tokens * START_FRACTION)
        self.tail_chars = max(1, int(tail_chars))
        # A compaction has to remove at least this much to be worth a request.
        self.min_gain_chars = min(self.tail_chars, int(self.threshold_tokens * CHARS_PER_TOKEN / 8))
        self.head_fold_chars = min(HEAD_FOLD_CHARS, int(self.threshold_tokens * CHARS_PER_TOKEN / 4))
        # What stands before the history, in the order it was first shown; only appended to.
        self._head: tuple[Any, ...] = ()
        # Fingerprint of the first history item shown after the head; None shows
        # the whole history (no compaction yet, or its boundary left the window).
        self._anchor: str | None = None
        # Where the notes are kept across restarts (attach_notes), if anywhere.
        self._notes_path: Path | None = None
        # Takes the places a new summary names into the place book and returns the summary without them
        # (summary_places.take, attached with the life store), if anything does.
        self.take_places: Callable[[str], tuple[str, dict[str, int]]] | None = None
        self._last_view_chars: int | None = None
        self._last_input_tokens: int | None = None
        # Fingerprints of the Skill messages the last compaction left out of every view after it.
        self._left: frozenset[str] = frozenset()
        # The latest whole-situation review is a durable head fact and must
        # lead the next compaction summary when one is available.
        self._review_conclusion: str | None = None

    def set_review_conclusion(self, conclusion: str | None) -> None:
        value = str(conclusion or "").strip()
        self._review_conclusion = value[:1500] or None

    def attach_notes(self, path: Path) -> None:
        """Keep the notes in this file; notes found there from an earlier process stand before the history.

        The notes lived only in this process, so a restart lost
        everything the world had taught the Agent.
        """
        self._notes_path = Path(path)
        if self._head:
            return
        try:
            stored = json.loads(self._notes_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(stored, dict):
            return
        parts = stored.get("summaries")
        if not isinstance(parts, list):
            parts = [stored.get("summary")]
        notes = [_bounded_summary(part.strip()) for part in parts if isinstance(part, str) and part.strip()]
        if notes:
            # The same head a compaction leaves: the notes, in order, before the history.
            self._head = tuple(_summary_item(note) for note in notes)
            self.emit("conversation_compaction_restored", summary_chars=sum(len(note) for note in notes),
                      summaries=len(notes))

    def _save_notes(self) -> None:
        notes = _summaries(self._head)
        if self._notes_path is None or not notes:
            return
        try:
            self._notes_path.parent.mkdir(parents=True, exist_ok=True)
            handle, temp = tempfile.mkstemp(prefix=self._notes_path.name, dir=str(self._notes_path.parent))
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump({"summary": "\n\n".join(notes), "summaries": notes, "t": round(time.time(), 3)}, out,
                          ensure_ascii=False)
            os.replace(temp, self._notes_path)
        except OSError as exc:
            self.emit("conversation_notes_not_saved", error_type=type(exc).__name__)

    def note_usage(self, input_tokens: int) -> None:
        """Real size of the request built from the last view."""
        if input_tokens > 0 and self._last_view_chars is not None:
            self._last_input_tokens = int(input_tokens)

    def estimate_tokens(self, view: list[Any], static_chars: int, live_chars: int = 0) -> int:
        chars = _chars(view) + live_chars
        if self._last_input_tokens is not None and self._last_view_chars is not None:
            return max(0, int(self._last_input_tokens + (chars - self._last_view_chars) / CHARS_PER_TOKEN))
        return int((chars + static_chars) / CHARS_PER_TOKEN) + UNSEEN_STATIC_TOKENS

    async def view(self, items: list[Any], *, static_chars: int = 0, live_chars: int = 0) -> list[Any]:
        """The items to send: everything, or summary plus what followed it.

        Never waits for a summary. Near the threshold the older part is
        summarized in the background; the request after it lands switches to
        summary plus every item from the snapshot point on. Past the threshold
        with no summary yet, the older part is left out of that one request.
        ``live_chars`` is what the caller appends after the view on every
        request (the current context); it is part of the size being judged.
        """
        items = list(items)
        self.adopt(items)
        start = self._anchor_index(items)
        view = self._render(items, start)
        estimate = self.estimate_tokens(view, static_chars, live_chars)
        if self.threshold_tokens and estimate >= self.start_tokens:
            split = self._split(items, start)
            if isinstance(split, str):
                self.emit("conversation_compaction_deferred", reason=split, estimated_size=estimate)
            else:
                self._begin(items, *split, estimate)
                if estimate >= self.threshold_tokens:
                    view = self._trimmed(items, start, *split)
                    self.emit("conversation_compaction_trimmed", estimated_size=estimate,
                              omitted_items=split[1] - split[0], after_chars=_chars(view))
        self._last_view_chars = _chars(view) + live_chars
        return view

    async def settle(self) -> None:
        """Wait for a summary in progress, if any; the next view adopts it."""
        pending = self._pending
        if pending is not None:
            await asyncio.wait({pending.task})

    # -- internals -------------------------------------------------------------

    def _anchor_index(self, items: list[Any]) -> int | None:
        if self._anchor is None:
            return None
        for index, item in enumerate(items):
            if item_fingerprint(item) == self._anchor:
                return index
        # The stored history no longer holds the boundary: the session window
        # slid past it. Everything the notes describe is out of sight now, so
        # they still hold; the head stays before the history and the next
        # compaction follows it. Dropped, they would leave the next notes to
        # begin from nothing.
        self.emit("conversation_compaction_orphaned", reason="anchor_missing",
                  summary_chars=sum(len(note) for note in _summaries(self._head)))
        self._anchor = None
        self._window_skills = None
        self._last_input_tokens = None
        return None

    def _lead(self, items: list[Any], start: int | None) -> list[Any]:
        """What the view shows before the history: the head, then mounts the window dropped."""
        if start is not None:
            return list(self._head)
        return [*self._head, *_skill_items(self._window_snapshot(items))]

    def _render(self, items: list[Any], start: int | None) -> list[Any]:
        return [*self._lead(items, start), *self._shown(items[start or 0:])]

    def _shown(self, items: list[Any]) -> list[Any]:
        """The history items without those the last compaction left out."""
        if not self._left:
            return items
        return [item for item in items
                if not (_is_skill_item(item) and item_fingerprint(item) in self._left)]

    def _window_snapshot(self, items: list[Any]) -> tuple[str, ...]:
        """Mounted Skills neither the head nor the session window shows.

        Taken again only when the window's first item changes, which already
        moves the prefix; otherwise it is the same set as the last request.
        """
        if not items:
            return ()
        first = item_fingerprint(items[0])
        if self._window_skills is None or self._window_skills[0] != first:
            texts = _not_shown(list(self.mounted_skills()), [*self._head, *items])
            if texts:
                self.emit("skill_mounts_reinserted", where="window_start", count=len(texts),
                          chars=sum(len(text) for text in texts))
            self._window_skills = (first, texts)
        return self._window_skills[1]

    def _split(self, items: list[Any], start: int | None) -> tuple[int, int] | str:
        """(first, tail) of the part a summary would replace, or why there is none worth one."""
        first = start or 0
        tail = self._tail_start(items, first)
        if tail is None:
            return "nothing_older_than_tail"
        if _chars(items[first:tail]) < self.min_gain_chars:
            # What is large is the part that stays. Summarizing the little
            # that is older would cost a request and the cache, every request.
            return "little_to_summarize"
        return first, tail

    def _begin(self, items: list[Any], first: int, tail: int, estimate: int) -> None:
        """Start summarizing items[first:tail] in the background, unless one is running or a retry is not due."""
        if self._pending is not None or time.monotonic() < self._retry_at:
            return
        older = items[first:tail]
        fold = _chars(list(self._head)) > self.head_fold_chars
        notes = "\n\n".join(_summaries(self._head))
        if fold:
            # The folded head keeps no player messages of its own: they go to the summary.
            older = [*_player_messages(list(self._head)), *older]
        label = "PREVIOUS_SUMMARY" if fold else "EARLIER_NOTES"
        previous = f"{label}:\n{notes}" if notes else ""
        # Mounted Skill messages are not history to summarise; the ones
        # still mounted are shown again after the summary.
        # Notes keep what was said and done, not what the model thought.
        transcript = _transcript([item for item in older
                                  if not _is_skill_item(item) and _field(item, "type") != "reasoning"])
        self.emit("conversation_compaction_started", estimated_size=estimate,
                  threshold=self.threshold_tokens, summarized_items=len(older),
                  kept_items=len(items) - tail, head_chars=_chars(list(self._head)), fold_head=fold)
        task = asyncio.create_task(asyncio.wait_for(self.summarize(previous, transcript), self.summary_timeout_s))
        self._pending = _Pending(task, item_fingerprint(items[tail]), len(older), time.monotonic(), fold)

    def adopt(self, items: list[Any]) -> bool:
        """Splice a finished summary in: the head, the summary, then every item from its snapshot point on.

        True when it did: the view's start moved, so the cached prefix moves with this request.
        """
        pending = self._pending
        if pending is None:
            return False
        if not pending.task.done():
            if time.monotonic() - pending.started < self.summary_timeout_s + PENDING_GRACE_S:
                return False
            # Its loop is gone or it ignored the time limit: no turn waits for it.
            pending.task.cancel()
        self._pending = None
        summary, failure = "", None
        try:
            summary = str(pending.task.result() or "").strip()
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self.emit("conversation_compaction_timed_out", timeout_s=self.summary_timeout_s,
                      summarized_items=pending.summarized_items)
            failure = "timed_out"
        except Exception as exc:
            self.emit("conversation_compaction_failed", error_type=type(exc).__name__, message=str(exc)[:300])
            failure = "failed"
        if not summary:
            if failure is None:
                self.emit("conversation_compaction_failed", error_type="EmptySummary", message="")
            self._retry_at = time.monotonic() + self.retry_after_s
            return False
        if self.take_places is not None:
            try:
                summary, counts = self.take_places(summary)
                self.emit("summary_places_taken", **counts)
            except Exception as exc:
                self.emit("summary_places_not_taken", error_type=type(exc).__name__, message=str(exc)[:300])
        if self._review_conclusion:
            summary = "LAST_REVIEW_CONCLUSION:\n" + self._review_conclusion + "\n\n" + summary
        summary = _bounded_summary(summary)
        start = self._anchor_index(items)
        # What the requests so far began with; the new head starts with it unchanged.
        lead = [] if pending.fold else self._lead(items, start)
        anchor = next((index for index, item in enumerate(items) if item_fingerprint(item) == pending.anchor), None)
        # Without its snapshot point in the window, the notes stand before the history.
        span = [] if anchor is None else items[start or 0:anchor]
        kept = items if anchor is None else items[anchor:]
        mounted = list(self.mounted_skills())
        held = [item for item in lead if not _is_skill_item(item) or _field(item, "content") in mounted]
        stale = len(lead) - len(held)
        lead = held
        skills = _not_shown(mounted, [*lead, *kept])
        head_before = _chars(list(self._head))
        self._head = (*lead, *_player_messages(span), _summary_item(summary), *_skill_items(skills))
        self._anchor = None if anchor is None else pending.anchor
        self._left = _left_at_boundary(kept, mounted)
        self._save_notes()
        self._window_skills = None
        # The calibration belonged to the larger request.
        self._last_input_tokens = None
        if pending.fold:
            self.emit("conversation_compaction_head_folded", head_chars_before=head_before,
                      head_chars_after=_chars(list(self._head)), limit_chars=self.head_fold_chars)
        if skills:
            self.emit("skill_mounts_reinserted", where="after_summary", count=len(skills),
                      chars=sum(len(text) for text in skills))
        self.emit("conversation_compaction_finished", before_items=len(items),
                  after_items=len(self._head) + len(kept) - len(self._left),
                  left_items=len(self._left), stale_skills_dropped=stale,
                  summarized_items=pending.summarized_items, summary_chars=len(summary),
                  waited_s=round(time.monotonic() - pending.started, 1), mounted_skills_reinserted=len(skills),
                  head_items=len(self._head))
        return True

    def _trimmed(self, items: list[Any], start: int | None, first: int, tail: int) -> list[Any]:
        """This request only: the older part left out with a note, while its summary is written."""
        lead = self._lead(items, start)
        note = (f"[{tail - first} older conversation items are left out of this request while their "
                "summary is being written. Use the conversation archive tools if an older exact exchange is needed.]")
        return [*lead, *_player_messages(items[first:tail]), _summary_item(note),
                *_skill_items(_not_shown(list(self.mounted_skills()), [*lead, *items[tail:]])),
                *self._shown(items[tail:])]

    def _tail_start(self, items: list[Any], first: int) -> int | None:
        """First index of the verbatim tail; never splits a tool call from its result."""
        budget, index = self.tail_chars, len(items)
        while index > first + 1:
            size = _chars([items[index - 1]])
            if size > budget and index < len(items):
                break
            budget -= size
            index -= 1
        calls = {
            _field(item, "call_id"): position
            for position, item in enumerate(items) if _field(item, "type") == "function_call"
        }
        moved = True
        while moved:
            moved = False
            for item in items[index:]:
                call = calls.get(_field(item, "call_id")) if _field(item, "type") == "function_call_output" else None
                if call is not None and call < index:
                    index, moved = call, True
                    break
            # A reasoning item belongs to the output item that follows it.
            while index > first and _field(items[index - 1], "type") == "reasoning":
                index, moved = index - 1, True
        if index <= first or index >= len(items):
            return None
        return index


def _left_at_boundary(kept: list[Any], mounted: list[str]) -> frozenset[str]:
    """The messages of Skills not mounted now, which a compaction leaves out of the history it keeps."""
    shown = set(mounted)
    return frozenset(item_fingerprint(item) for item in kept
                     if _is_skill_item(item) and str(_field(item, "content")).startswith(SKILL_MOUNTED_PREFIX)
                     and _field(item, "content") not in shown)


def _is_cut_note(line: str) -> bool:
    return line.startswith(CUT_NOTE_START) and CUT_NOTE_TEXT in line


def _player_part(item: Any) -> Any | None:
    """The item reduced to what the player said, or None if it is all harness facts.

    Harness facts enter the conversation as user-role input too. They are
    history like any tool result and belong in the summary; kept verbatim they
    would make every compaction carry all of them forward.
    """
    content = _field(item, "content")
    if not isinstance(content, str) or HARNESS_FACT_PREFIX not in content:
        return item
    # A harness fact that was cut ends with the note of the cut on a line of
    # its own. Read as something the player said, each such note stood before
    # the summary, and the oldest left with every new message: the request
    # then began differently and repeated nothing the provider had cached.
    spoken = "\n".join(line for line in content.split("\n")
                       if not line.startswith(HARNESS_FACT_PREFIX) and not _is_cut_note(line))
    if not spoken.strip():
        return None
    return {**item, "content": spoken} if isinstance(item, dict) else item


def _player_messages(items: list[Any]) -> list[Any]:
    """What the player actually said, in order, without repeats or old summaries."""
    kept: list[Any] = []
    for item in items:
        if not _is_user(item) or _is_summary(item) or _is_skill_item(item):
            continue
        item = _player_part(item)
        if item is None:
            continue
        if kept and _field(kept[-1], "content") == _field(item, "content"):
            continue
        kept.append(item)
    return kept


__all__ = [
    "ConversationCompactor",
    "MAX_ITEM_CHARS",
    "bound_item",
    "DEFAULT_COMPACT_THRESHOLD_TOKENS",
    "SUMMARY_HEADER",
    "SUMMARY_INSTRUCTIONS",
    "item_fingerprint",
]
