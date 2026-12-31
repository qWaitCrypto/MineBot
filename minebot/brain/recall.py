"""Define a common query and result format for persistent knowledge.

The application queries explicit memory, conversation and observation
archives, Skills and the advisory wiki. Each result contains a bounded
summary, its source and a handle for retrieving the full artifact.
Provenance identifies the source without assigning a confidence score.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

JsonObject = dict[str, object]


class RecallKind(str, Enum):
    MEMORY = "memory"
    CONVERSATION = "conversation"
    OBSERVATION = "observation"
    SKILL = "skill"
    WIKI = "wiki"


ALL_RECALL_KINDS = frozenset(RecallKind)

# Kinds that reach outside the server for advisory prose. They are excluded
# from the default fan-out because a recall on the hot path must never block
# on a network call; asking for them is an explicit choice.
EXTERNAL_RECALL_KINDS = frozenset({RecallKind.WIKI})

DEFAULT_RECALL_KINDS = ALL_RECALL_KINDS - EXTERNAL_RECALL_KINDS

DEFAULT_LIMIT = 8
MAX_LIMIT = 50


@dataclass(frozen=True)
class RecallQuery:
    text: str = ""
    kinds: frozenset[RecallKind] = DEFAULT_RECALL_KINDS
    limit: int = DEFAULT_LIMIT
    per_kind_limit: int | None = None
    # Optional live-world locality for spatial memories.  Other recall
    # sources simply ignore these fields; the memory source uses them to
    # return facts that apply at the Body's current place even when their
    # wording does not match the current goal.
    center: tuple[float, float, float] | None = None
    radius: float | None = None
    dimension: str | None = None

    def bounded_limit(self) -> int:
        return max(1, min(MAX_LIMIT, int(self.limit)))

    def bounded_per_kind_limit(self) -> int:
        if self.per_kind_limit is None:
            return self.bounded_limit()
        return max(1, min(MAX_LIMIT, int(self.per_kind_limit)))


@dataclass(frozen=True)
class RecallItem:
    kind: RecallKind
    handle: str            # resolvable through the owning archive/memory tool
    projection: JsonObject  # bounded; never the full payload
    provenance: str         # source-as-trust, never a confidence score
    score: float = 0.0


@dataclass(frozen=True)
class RecallResult:
    items: tuple[RecallItem, ...] = ()
    truncated: bool = False
    # Kinds that were asked for but could not answer (store absent, or an
    # advisory source failed). Recorded, never silently dropped: an empty
    # result and an unavailable source mean very different things.
    unavailable: tuple[str, ...] = ()
    errors: tuple[str, ...] = field(default_factory=tuple)

    def by_kind(self, kind: RecallKind) -> tuple[RecallItem, ...]:
        return tuple(item for item in self.items if item.kind is kind)

    def handles(self) -> tuple[str, ...]:
        return tuple(item.handle for item in self.items)


class Recall(Protocol):
    def recall(self, query: RecallQuery) -> RecallResult: ...


class RecallSource(Protocol):
    """One store's contribution to a recall fan-out."""

    kind: RecallKind

    def search(self, text: str, *, limit: int) -> tuple[RecallItem, ...]: ...


def merge_recall_items(
    groups: tuple[tuple[RecallItem, ...], ...],
    *,
    limit: int,
) -> tuple[tuple[RecallItem, ...], bool]:
    """Interleave per-source results fairly, then bound the total.

    Round-robin rather than global score sort: scores from different stores
    are not comparable (a lexical memory score and a wiki rank measure
    different things), so ranking across them would be a false precision.
    Fair interleaving keeps every consulted source represented.
    """

    queues = [list(group) for group in groups if group]
    merged: list[RecallItem] = []
    total = sum(len(queue) for queue in queues)
    while queues and len(merged) < limit:
        for queue in list(queues):
            if not queue:
                queues.remove(queue)
                continue
            merged.append(queue.pop(0))
            if len(merged) >= limit:
                break
    return tuple(merged), total > len(merged)


__all__ = [
    "ALL_RECALL_KINDS",
    "DEFAULT_LIMIT",
    "DEFAULT_RECALL_KINDS",
    "EXTERNAL_RECALL_KINDS",
    "MAX_LIMIT",
    "Recall",
    "RecallItem",
    "RecallKind",
    "RecallQuery",
    "RecallResult",
    "RecallSource",
    "merge_recall_items",
]
