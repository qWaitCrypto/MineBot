"""Runtime lifecycle for Agent-authored standing orders.

The book evaluates only the ``where`` facts supplied by the Body.  It never
chooses a target or changes a call's arguments beyond the existing rule
binding.  Action dispatch remains with the normal Body tool path.
"""
from __future__ import annotations

import copy
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from minebot.app import guards


def _fact_keys(node: Any) -> set[str]:
    if not isinstance(node, Mapping):
        return set()
    keys: set[str] = set()
    for key, value in node.items():
        if key in ("all", "any") and isinstance(value, list):
            for child in value:
                keys.update(_fact_keys(child))
        elif key == "not":
            keys.update(_fact_keys(value))
        elif key not in ("at_least", "at_most", "within", "in_sight", "ready", "tier"):
            keys.add(str(key))
    return keys


@dataclass
class _Entry:
    rule: dict[str, Any]
    version: int
    started_at: float
    fired: int = 0
    last_scope: str = "session"
    last_fingerprint: str | None = None
    last_verdict: str | None = None
    expired: str | None = None


class StandingOrderBook:
    """A bounded, observable set of session and encounter-scoped orders."""

    def __init__(self, emit: Callable[..., Any] | None = None, *, now: Callable[[], float] = time.monotonic) -> None:
        self._emit = emit
        self._now = now
        self._entries: dict[str, _Entry] = {}
        self._session = 0
        self._encounter: str | None = None

    def _trace(self, event: str, **payload: Any) -> None:
        if callable(self._emit):
            self._emit(event, **payload)

    @staticmethod
    def _key(index: int, rule: Mapping[str, Any]) -> str:
        return str(rule.get("id") or f"rule_{index}")

    @staticmethod
    def _scope(rule: Mapping[str, Any]) -> str:
        value = rule.get("valid_for", rule.get("scope", "session"))
        if isinstance(value, Mapping):
            value = value.get("kind", "session")
        return str(value or "session")

    def sync(self, rules: list[Mapping[str, Any]] | None, *, encounter_id: str | None = None) -> None:
        """Install the latest profile list while retaining lifecycle counters."""
        if self._encounter != encounter_id:
            self.encounter_ended(self._encounter)
        self._encounter = encounter_id
        incoming: dict[str, _Entry] = {}
        for index, raw in enumerate(rules or []):
            if not isinstance(raw, Mapping):
                continue
            rule = copy.deepcopy(dict(raw))
            key = self._key(index, rule)
            version = int(rule.get("version") or 1)
            previous = self._entries.get(key)
            if previous is not None and version <= previous.version:
                # Compare authored contents at the same version. Polling a rule must never renew it.
                if dict(rule, version=previous.version) == dict(previous.rule, version=previous.version):
                    incoming[key] = previous
                    continue
                version = previous.version + 1
                rule["version"] = version
            scope = self._scope(rule)
            incoming[key] = _Entry(rule, version, self._now(), last_scope=scope)
            self._trace("standing_order_written", rule=key, version=version,
                        scope=scope, reason=rule.get("reason"))
        for key, old in self._entries.items():
            if key not in incoming:
                self._trace("standing_order_expired", rule=key, version=old.version, reason="removed")
        self._entries = incoming

    @staticmethod
    def _until_holds(rule: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
        condition = rule.get("until")
        if condition in (None, {}, ""):
            return False
        return guards.verdict(condition, facts) == guards.HOLDS

    def active(self, facts: Mapping[str, Any], *, encounter_id: str | None = None) -> list[dict[str, Any]]:
        now = self._now()
        current_encounter = encounter_id if encounter_id is not None else self._encounter
        result: list[dict[str, Any]] = []
        for key, entry in list(self._entries.items()):
            rule = entry.rule
            scope = entry.last_scope
            if entry.expired is not None:
                continue
            if scope == "encounter" and (current_encounter is None or current_encounter != self._encounter):
                continue
            for_s = rule.get("for_s", rule.get("for"))
            if isinstance(for_s, (int, float)) and not isinstance(for_s, bool) and now - entry.started_at >= float(for_s):
                self._trace("standing_order_expired", rule=key, version=entry.version, reason="for_s")
                entry.expired = "for_s"
                continue
            if self._until_holds(rule, facts):
                self._trace("standing_order_expired", rule=key, version=entry.version, reason="until")
                entry.expired = "until"
                continue
            predicate = rule.get("where")
            fingerprint = json.dumps({key: facts.get(key) for key in sorted(_fact_keys(predicate))},
                                     sort_keys=True, default=str)[:1000]
            if entry.fired and entry.last_fingerprint == fingerprint:
                continue
            verdict = guards.verdict(predicate, facts)
            if verdict != guards.HOLDS:
                # A predicate that ceased to hold can become true again with the same readings.
                entry.last_fingerprint = None
                marker = f"{fingerprint}:{verdict}"
                if entry.last_verdict != marker:
                    self._trace("standing_order_evaluated", rule=key, version=entry.version,
                                holds=False, verdict=verdict, scope=scope, fired=entry.fired)
                    entry.last_verdict = marker
                continue
            marker = f"{fingerprint}:{verdict}"
            if entry.last_verdict != marker:
                self._trace("standing_order_evaluated", rule=key, version=entry.version,
                            holds=True, scope=scope, fired=entry.fired)
                entry.last_verdict = marker
            visible = copy.deepcopy(rule)
            visible["id"] = key
            visible["version"] = entry.version
            visible["valid_for"] = scope
            visible["fired"] = entry.fired
            result.append(visible)
        return result

    def evaluate(self, facts: Mapping[str, Any], *, encounter_id: str | None = None) -> list[dict[str, Any]]:
        """Evaluate on the current fact sample and trace the result."""
        rows = self.active(facts, encounter_id=encounter_id)
        return rows

    def fire(self, key: str, *, encounter_id: str | None = None,
             facts: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        entry = self._entries.get(key)
        if entry is None or entry.expired is not None:
            return None
        if entry.last_scope == "encounter" and (encounter_id is None or encounter_id != self._encounter):
            return None
        if entry.last_scope == "session" and self._until_holds(entry.rule, facts or {}):
            entry.expired = "until"
            self._trace("standing_order_expired", rule=key, version=entry.version, reason="until")
            return None
        for_s = entry.rule.get("for_s", entry.rule.get("for"))
        if isinstance(for_s, (int, float)) and not isinstance(for_s, bool) and self._now() - entry.started_at >= float(for_s):
            entry.expired = "for_s"
            self._trace("standing_order_expired", rule=key, version=entry.version, reason="for_s")
            return None
        entry.fired += 1
        if facts is not None:
            keys = _fact_keys(entry.rule.get("where"))
            entry.last_fingerprint = json.dumps({key: (facts or {}).get(key) for key in sorted(keys)},
                                                sort_keys=True, default=str)[:1000]
        self._trace("standing_order_fired", rule=key, version=entry.version, count=entry.fired,
                    scope=entry.last_scope)
        return copy.deepcopy(entry.rule)

    def encounter_ended(self, encounter_id: str | None) -> None:
        if encounter_id is None or self._encounter != encounter_id:
            return
        for key, entry in list(self._entries.items()):
            if entry.last_scope == "encounter" and entry.expired is None:
                self._trace("standing_order_expired", rule=key, version=entry.version, reason="encounter_end")
                entry.expired = "encounter_end"
        self._encounter = None

    def has_orders(self) -> bool:
        return any(entry.expired is None for entry in self._entries.values())

    def fact_keys(self) -> set[str]:
        keys: set[str] = set()
        for entry in self._entries.values():
            if entry.expired is None:
                keys.update(_fact_keys(entry.rule.get("where")))
                keys.update(_fact_keys(entry.rule.get("until")))
        return keys

    def context_tail(self, facts: Mapping[str, Any], *, encounter_id: str | None = None,
                     char_limit: int = 1200) -> str:
        """Render every unexpired order for the Agent's request-local context."""
        now = self._now()
        current_encounter = encounter_id if encounter_id is not None else self._encounter
        lines: list[str] = []
        for key, entry in self._entries.items():
            rule, scope = entry.rule, entry.last_scope
            if entry.expired is not None:
                continue
            if scope == "encounter" and (current_encounter is None or current_encounter != self._encounter):
                continue
            for_s = rule.get("for_s", rule.get("for"))
            if isinstance(for_s, (int, float)) and not isinstance(for_s, bool) and now - entry.started_at >= float(for_s):
                self._trace("standing_order_expired", rule=key, version=entry.version, reason="for_s")
                entry.expired = "for_s"
                continue
            if self._until_holds(rule, facts):
                self._trace("standing_order_expired", rule=key, version=entry.version, reason="until")
                entry.expired = "until"
                continue
            when = str(rule.get("when") or rule.get("where") or "condition")
            then = str(rule.get("then") or rule.get("call") or "action")
            reason = str(rule.get("reason") or "")
            line = f"- {key} v{entry.version} [{scope}; fired {entry.fired}]: {when} -> {then}"
            if reason:
                line += f" ({reason})"
            lines.append(line)
        if not lines:
            return ""
        text = "STANDING ORDERS IN FORCE\n" + "\n".join(lines)
        if len(text) <= char_limit:
            return text
        suffix = "\n[standing orders truncated]"
        return text[:max(0, char_limit - len(suffix))].rstrip() + suffix

    def visible(self, facts: Mapping[str, Any], *, encounter_id: str | None = None, limit: int = 8,
                rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Compact context projection with a hard row limit."""
        active = self.active(facts, encounter_id=encounter_id) if rows is None else rows
        active = active[:max(0, int(limit))]
        return [{key: row[key] for key in ("id", "version", "when", "then", "valid_for", "fired", "reason") if key in row}
                for row in active]


__all__ = ["StandingOrderBook"]
