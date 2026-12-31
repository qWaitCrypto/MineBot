"""A death that follows what the Agent wrote goes back to the Agent.

Decision chooses among options, and some of them are the Agent's own words: a rule it wrote (rule_2: when X,
then call Y) or an item of its ladder (need_<id>). When one of those was what Decision chose and then the
Body died, the Agent hears it in the death notice with the rule or item in its words, what the frame said at
the choice, the option as it was offered, and what happened. The Agent decides what to change; no layer here
edits a rule or judges one. A contradiction goes to the trace and the logs only.

The choice in force is the latest one Decision made: any other choice replaces it. A rule's call is meant to
end within a minute, an item runs until the ladder moves on, so each has its own window; outside it what
happens is not put to that choice. A death is told in the death notice that wakes the Agent anyway
(body_events.agent_event_data).
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Mapping

from minebot.app import reflex_question as rq
from minebot.app.ledger import chosen_need

# How long after the choice what happens is put to it.
RULE_WINDOW_S = 60.0
ITEM_WINDOW_S = 600.0
_FRAME_KEYS = ("position", "dimension", "health")


@dataclass
class Choice:
    kind: str                     # "rule" or "item"
    key: str                      # the option's name: rule_2, need_<id>
    says: str                     # the rule or item in the Agent's words
    option: str                   # the option as Decision was offered it
    frame: dict[str, Any]         # the few facts of the frame it chose in
    at: float

    @property
    def window_s(self) -> float:
        return RULE_WINDOW_S if self.kind == "rule" else ITEM_WINDOW_S

    def raw(self, now: float) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.key, "says": self.says, "option": self.option, "frame": dict(self.frame),
                "chosen_s_before": round(max(0.0, now - self.at), 1)}


def _frame_of(facts: Mapping[str, Any]) -> dict[str, Any]:
    frame = {key: facts[key] for key in _FRAME_KEYS if key in facts}
    if "position" not in frame and "pos" in facts:
        frame["position"] = facts["pos"]
    try:
        frame["saw"] = rq.nearest_hostile_words(facts)
    except Exception:
        pass
    return frame


def _rule_words(rule: Mapping[str, Any]) -> str:
    when = str(rule.get("when") or "").strip().removeprefix("when ").removeprefix("When ")
    then = str(rule.get("then") or "").strip().rstrip(".")
    return f"when {when}, {then}"


def choice_of(choice: Any, facts: Mapping[str, Any], option: str | None, now: float) -> Choice | None:
    """The Agent's rule or item a Decision choice named, as it stood in these facts; None for any other choice."""
    if not isinstance(choice, str):
        return None
    if choice.startswith(rq.PROJECT_CALL) and (method := rq.ordinary_rule(choice, facts)):
        return Choice("item", choice, method["purpose"], option or method["method"], _frame_of(facts), now)
    if choice.startswith(rq.RULE_PREFIX):
        try:
            rule = rq.agent_rules(facts)[int(choice.removeprefix(rq.RULE_PREFIX)) - 1]
        except (ValueError, IndexError):
            return None
        shown = option
        if shown is None:
            try:
                shown = rq.chosen_option_text(choice, facts)
            except Exception:
                shown = ""
        return Choice("rule", choice, _rule_words(rule), shown or "", _frame_of(facts), now)
    if chosen_need(choice) is not None:
        profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
        item = next((entry for entry in profile.get("projects") or []
                     if isinstance(entry, Mapping) and entry.get("id") == chosen_need(choice)), None)
        if item is None:
            return None
        when = str(item.get("when") or "").strip().rstrip(".")
        says = f"{item['id']}: {item.get('intent', '')}".rstrip() + (f" It fits when {when}." if when else "")
        return Choice("item", choice, says, option or "", _frame_of(facts), now)
    return None


class AgentChoices:
    """The choice Decision made last, when it was one of the Agent's own, kept once per runtime."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current: Choice | None = None

    @classmethod
    def of(cls, runtime: Any) -> "AgentChoices":
        found = getattr(runtime, "agent_choices", None)
        if isinstance(found, cls):
            return found
        made = cls()
        try:
            runtime.agent_choices = made
        except Exception:
            pass
        return made

    def chose(self, choice: Any, facts: Mapping[str, Any], option: str | None = None, now: float | None = None) -> None:
        """Decision chose this: the latest choice replaces the one before it, an ordinary choice leaves none."""
        made = choice_of(choice, facts, option, time.monotonic() if now is None else now)
        with self._lock:
            self._current = made

    def standing(self, *, now: float | None = None) -> Choice | None:
        """The Agent's choice that is in force: inside its window."""
        now = time.monotonic() if now is None else now
        with self._lock:
            found = self._current
        if found is None or now - found.at > found.window_s:
            return None
        return found

    def take(self, now: float | None = None) -> dict[str, Any] | None:
        """The choice in force at a death, as the death notice carries it; none after."""
        now = time.monotonic() if now is None else now
        found = self.standing(now=now)
        with self._lock:
            self._current = None
        return None if found is None else found.raw(now)


def counterexample(raw: Mapping[str, Any], happened: str) -> dict[str, Any]:
    """What the Agent is handed: its rule or item, the frame and option at the choice, and what happened."""
    frame = raw.get("frame") if isinstance(raw.get("frame"), Mapping) else {}
    where = f" at {[round(float(part)) for part in frame['position']]}" if isinstance(frame.get("position"), (list, tuple)) else ""
    health = f", health {float(frame['health']):.0f}" if isinstance(frame.get("health"), (int, float)) else ""
    saw = f", {frame['saw']}" if frame.get("saw") else ""
    mine = "your rule" if raw.get("kind") == "rule" else "your ladder item"
    option = f" The option Decision read said: “{raw['option']}”" if raw.get("option") else ""
    return {
        "of": raw.get("kind"), "id": raw.get("id"), "says": raw.get("says"), "frame_then": dict(frame),
        "option_said": raw.get("option") or None, "chosen_s_before": raw.get("chosen_s_before"), "happened": happened,
        "said": (f"Decision chose {mine} {raw.get('id')} ({raw.get('says')}) {raw.get('chosen_s_before')} s before this."
                 f" The frame then: the Body{where}{health}{saw}.{option} What happened: {happened}"),
    }
