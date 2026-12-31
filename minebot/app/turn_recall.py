"""What the per-turn recall asks for, how it ranks, and how it reads.

The Agent's input gets a few memories at the start of each turn. They are
chosen by the Body's situation, not by the opening goal:

- where it is: memories with a point within the spatial radius of the Body
  (the memory source's "nearby" lane);
- what it is doing: the running (or last seen) ladder item's id and the words
  of its intent, and the tool names and reasons of the latest failed Body
  calls, matched against memory text anywhere (the "related" lane), so a note
  about dig_down comes back when dig_down has just failed;
- what just happened: the kind and the cause of the latest hurt or death.

Ranking is one fixed formula over every candidate (memories and skills):

    score = near + recent + danger + 2 * relevance

    near      = 1 / (1 + d / 8)         d = blocks from the Body to the memory's
                                        point, same dimension; 0 without a point
                                        or in another dimension
    recent    = 1 / (1 + age_min / 30)  age of the memory's last update; 0 unknown
    danger    = min(1.5, 0.5 + 0.25 * (occurrences - 1))
                                        for a danger place the program recorded
                                        (subject_key "danger:..."); 0 otherwise
    relevance = min(1, sum of the weights of the situation terms found in the
                item's text)            failed tool name 1.0, its reason 0.5,
                                        hurt kind and cause 1.0 ("died" 0.5),
                                        ladder item id 0.5, intent words 0.25

Ties keep the order the sources gave. At most TURN_RECALL_MAX_ITEMS items and
TURN_RECALL_MAX_CHARS characters of rendered text are injected; the rest is
cut from the lowest score up. The program only measures (distance, age,
counts, word overlap); what a memory means is the Agent's to read.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from minebot.brain.recall import RecallItem, RecallKind

TURN_RECALL_MAX_ITEMS = 6
TURN_RECALL_MAX_CHARS = 1200
# Candidates asked from each source before ranking.
TURN_RECALL_CANDIDATES = 24
# Each source answers within this or is left out of this turn's recall.
TURN_RECALL_SOURCE_TIMEOUT_S = 0.2
# Failures and hurts older than this no longer describe the situation.
RECENT_SITUATION_S = 600.0
TURN_RECALL_RADIUS = 32.0
ITEM_TEXT_LIMIT = 240

WEIGHT_FAILED_TOOL = 1.0
WEIGHT_FAILURE_REASON = 0.5
WEIGHT_HURT = 1.0
WEIGHT_DIED = 0.5
WEIGHT_LADDER_ID = 0.5
WEIGHT_INTENT_WORD = 0.25
INTENT_WORDS_KEPT = 8
_INTENT_STOP_WORDS = frozenset({
    "about", "after", "again", "also", "before", "being", "best", "each", "every", "from", "have",
    "into", "just", "keep", "less", "make", "more", "most", "much", "need", "near", "next", "once",
    "only", "other", "over", "same", "some", "such", "than", "that", "their", "them", "then", "there",
    "these", "they", "this", "those", "through", "till", "until", "very", "want", "were", "what",
    "when", "where", "which", "while", "will", "with", "without", "your",
})
_COMPASS = ("north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west")


@dataclass(frozen=True)
class SituationTerm:
    text: str
    weight: float
    origin: str


@dataclass(frozen=True)
class Situation:
    position: tuple[float, float, float] | None = None
    dimension: str | None = None
    terms: tuple[SituationTerm, ...] = ()

    def query_text(self) -> str:
        return " ".join(term.text for term in self.terms)


def situation_terms(
    *,
    ladder_item: str | None = None,
    ladder_intent: str | None = None,
    failures: Sequence[tuple[str, str | None]] = (),
    hurt: tuple[str, str | None] | None = None,
) -> tuple[SituationTerm, ...]:
    """The words that say what the Body is doing and what just happened."""
    terms: dict[str, SituationTerm] = {}

    def add(text: object, weight: float, origin: str) -> None:
        clean = " ".join(str(text or "").split()).strip()
        if not clean:
            return
        key = clean.casefold()
        current = terms.get(key)
        if current is None or current.weight < weight:
            terms[key] = SituationTerm(clean, weight, origin)

    if hurt is not None:
        kind, cause = hurt
        if kind == "death":
            add("died", WEIGHT_DIED, "death")
        else:
            add(kind, WEIGHT_HURT, "hurt")
        add(cause, WEIGHT_HURT, "hurt_cause")
    for tool, reason in failures:
        add(tool, WEIGHT_FAILED_TOOL, "failed_tool")
        add(reason, WEIGHT_FAILURE_REASON, "failure_reason")
    add(ladder_item, WEIGHT_LADDER_ID, "ladder_item")
    words = [
        word for word in re.findall(r"[a-z0-9]+", str(ladder_intent or "").casefold())
        if len(word) >= 4 and word not in _INTENT_STOP_WORDS
    ]
    for word in list(dict.fromkeys(words))[:INTENT_WORDS_KEPT]:
        add(word, WEIGHT_INTENT_WORD, "ladder_intent")
    return tuple(terms.values())


def _normal_words(text: object) -> str:
    return " ".join(re.sub(r"[_\-]+", " ", str(text or "").casefold()).split())


def item_text(item: RecallItem) -> str:
    projection = item.projection
    if item.kind is RecallKind.SKILL:
        return f"{projection.get('name') or ''} {projection.get('description') or ''}"
    return " ".join(
        str(projection.get(key) or "") for key in ("title", "excerpt", "content", "subject_key")
    )


def relevance(item: RecallItem, terms: Iterable[SituationTerm]) -> float:
    haystack = _normal_words(item_text(item))
    total = 0.0
    for term in terms:
        needle = _normal_words(term.text)
        if needle and re.search(r"(?<![a-z0-9])" + re.escape(needle), haystack):
            total += term.weight
    return min(1.0, total)


def _point(projection: Mapping[str, object]) -> tuple[float, float, float] | None:
    point = projection.get("point")
    if isinstance(point, (list, tuple)) and len(point) == 3:
        try:
            return float(point[0]), float(point[1]), float(point[2])
        except (TypeError, ValueError):
            return None
    return None


def _dimension_key(value: object) -> str:
    return str(value or "").removeprefix("minecraft:")


def _same_dimension(projection: Mapping[str, object], situation: Situation) -> bool:
    memory_dimension = _dimension_key(projection.get("dimension"))
    body_dimension = _dimension_key(situation.dimension)
    return not memory_dimension or not body_dimension or memory_dimension == body_dimension


def _age_s(projection: Mapping[str, object], now: datetime) -> float | None:
    raw = projection.get("updated_at") or projection.get("created_at")
    if not raw:
        return None
    try:
        stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return max(0.0, (now - stamp).total_seconds())


def _occurrences(projection: Mapping[str, object]) -> int:
    try:
        return max(1, int(projection.get("occurrences") or 1))
    except (TypeError, ValueError):
        return 1


def _is_danger_place(item: RecallItem) -> bool:
    return item.kind is RecallKind.MEMORY and str(item.projection.get("subject_key") or "").startswith("danger:")


def score(item: RecallItem, situation: Situation, now: datetime) -> float:
    """The module docstring's formula."""
    projection = item.projection
    near = 0.0
    point = _point(projection)
    if point is not None and situation.position is not None and _same_dimension(projection, situation):
        near = 1.0 / (1.0 + math.dist(point, situation.position) / 8.0)
    age = _age_s(projection, now)
    recent = 0.0 if age is None else 1.0 / (1.0 + age / 60.0 / 30.0)
    danger = min(1.5, 0.5 + 0.25 * (_occurrences(projection) - 1)) if _is_danger_place(item) else 0.0
    return near + recent + danger + 2.0 * relevance(item, situation.terms)


def _ago(seconds: float) -> str:
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 48 * 3600:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} days ago"


def where_from_body(point: tuple[float, float, float], body: tuple[float, float, float]) -> str:
    """'23 blocks north-east of you, 12 below' (north is -Z, east is +X)."""
    dx, dy, dz = point[0] - body[0], point[1] - body[1], point[2] - body[2]
    horizontal = math.hypot(dx, dz)
    parts = []
    if horizontal >= 1.5:
        bearing = math.degrees(math.atan2(dx, -dz)) % 360.0
        parts.append(f"{round(horizontal)} blocks {_COMPASS[int((bearing + 22.5) // 45) % 8]} of you")
    if dy >= 2:
        parts.append(f"{round(dy)} above" if parts else f"{round(dy)} blocks above you")
    elif dy <= -2:
        parts.append(f"{round(-dy)} below" if parts else f"{round(-dy)} blocks below you")
    return ", ".join(parts) if parts else "where you are now"


def render(item: RecallItem, situation: Situation, now: datetime) -> str:
    projection = item.projection
    if item.kind is RecallKind.SKILL:
        text = f"skill {projection.get('name') or item.handle}: {projection.get('description') or ''}"
        return _shorten(text, ITEM_TEXT_LIMIT)
    text = str(projection.get("excerpt") or projection.get("content") or projection.get("title") or item.handle)
    text = _shorten(text, ITEM_TEXT_LIMIT)
    point = _point(projection)
    if point is not None:
        text += " at (" + ", ".join(f"{value:.1f}" for value in point) + ")"
        if not _same_dimension(projection, situation):
            text += f" in {_dimension_key(projection.get('dimension'))}"
        elif situation.position is not None:
            text += ": " + where_from_body(point, situation.position)
    age = _age_s(projection, now)
    if _is_danger_place(item):
        count = _occurrences(projection)
        text += "; once" if count == 1 else f"; {count} times"
        if age is not None:
            text += (", " if count == 1 else ", last ") + _ago(age)
    elif age is not None:
        text += f"; noted {_ago(age)}"
    return text


def _shorten(text: str, limit: int) -> str:
    clean = " ".join(str(text).split())
    return clean if len(clean) <= limit else clean[: limit - 3].rstrip() + "..."


def signature(item: RecallItem) -> str:
    """Changes when the memory changes (another occurrence, an edit)."""
    projection = item.projection
    return f"{projection.get('updated_at') or ''}|{projection.get('occurrences') or ''}"


@dataclass(frozen=True)
class Chosen:
    item: RecallItem
    score: float
    text: str


def choose(
    items: Sequence[RecallItem],
    situation: Situation,
    now: datetime,
    *,
    shown_last_turn: Mapping[str, str] | None = None,
    max_items: int = TURN_RECALL_MAX_ITEMS,
    max_chars: int = TURN_RECALL_MAX_CHARS,
) -> list[Chosen]:
    """Rank, drop what the last turn already showed unchanged, then bound."""
    shown = shown_last_turn or {}
    unique: dict[str, RecallItem] = {}
    for item in items:
        if item.handle in unique:
            continue
        if shown.get(item.handle) == signature(item):
            continue
        unique[item.handle] = item
    ranked = sorted(
        ((score(item, situation, now), item) for item in unique.values()),
        key=lambda pair: -pair[0],
    )
    chosen: list[Chosen] = []
    used = 0
    for value, item in ranked:
        if len(chosen) >= max_items:
            break
        text = render(item, situation, now)
        cost = len(text) + (3 if chosen else 0)  # " | " between items
        if used + cost > max_chars:
            break
        chosen.append(Chosen(item, round(value, 4), text))
        used += cost
    return chosen


__all__ = [
    "Chosen",
    "RECENT_SITUATION_S",
    "Situation",
    "SituationTerm",
    "TURN_RECALL_CANDIDATES",
    "TURN_RECALL_MAX_CHARS",
    "TURN_RECALL_MAX_ITEMS",
    "TURN_RECALL_RADIUS",
    "TURN_RECALL_SOURCE_TIMEOUT_S",
    "choose",
    "render",
    "score",
    "signature",
    "situation_terms",
    "where_from_body",
]
