"""Who started a Body action, said to the Agent as a plain fact beside the action.

The Agent learnt which of its own entries moved the Body only from results: a fight it had ruled out kept
starting, and it rewrote one source per turn until it found the one. Every Body action it hears of names
its source, in one clause and as a field another reader can match on.

started_by is one of:
  "agent_call"          the Agent's own call
  "rule:<n>"            the Agent's standing rule n, as Decision's frame numbered it (rq.agent_rules)
  "item:<id>"           a ladder item's step
  "builtin:<choice>"    the Body's own default or fight-back, chosen by Decision with no rule of the Agent's
  "protection:<choice>" one of Decision's protective options
  "instinct:<kind>"     the Body's own reflex (Body fact instinct)
written_at, for a rule or an item, is when the Agent last wrote that entry (the life profile's change rows).
"""
from __future__ import annotations

import calendar
import time
from typing import Any, Iterable, Mapping

from minebot.app import reflex_question as rq
from minebot.app.life_profile import body_item

STARTED_BY, WRITTEN_AT, WORDS = "started_by", "written_at", "started_by_words"
AGENT_CALL = "agent_call"

# The Body's own work: fight-back and the defaults it runs though they protect nothing.
_BUILTIN_WORDS = {"engage": "fight-back", "eat": "eating",
                  "scoop_water": "scooping of water"}
# Decision's protective options other than the Body's own fight-back; stay_put holds harmed work.
_PROTECTION = frozenset({*rq.PROTECTIVE, "stay_put"}) - {"engage"}


def of_choice(choice: str, facts: Mapping[str, Any], *, item: str | None = None,
              changes: Iterable[Mapping[str, Any]] = (), now: float | None = None) -> dict[str, Any]:
    """The source of a Body action Decision chose on these frame facts. item is the running ladder item
    whose own rules were in the frame (facts item_rules), if any; changes are the life profile's rows."""
    if choice.startswith(rq.PROJECT_CALL) and (rule := rq.ordinary_rule(choice, facts)):
        return of_item(rule["project"], profile=facts.get("life_profile"), changes=changes, now=now)
    if choice.startswith(rq.RULE_PREFIX):
        return _rule(choice, facts, item=item, changes=changes, now=now)
    if choice in _PROTECTION:
        return {STARTED_BY: f"protection:{choice}", WORDS: f"started by Decision's protection: {choice} (no rule of yours)"}
    words = _BUILTIN_WORDS.get(choice, choice)
    return {STARTED_BY: f"builtin:{choice}", WORDS: f"started by the Body's own {words} (no rule of yours)"}


def of_context(context: Mapping[str, Any], *, profile: Mapping[str, Any] | None = None,
               changes: Iterable[Mapping[str, Any]] = (), now: float | None = None) -> dict[str, Any]:
    """The source of a call from its supervision context; {} when the context names none."""
    if context.get(STARTED_BY):
        return {key: context[key] for key in (STARTED_BY, WRITTEN_AT, WORDS) if context.get(key)}
    if context.get("is_agent_call"):
        return {STARTED_BY: AGENT_CALL, WORDS: "started by your call"}
    item_id = context.get("life_project_id") or context.get("item_id")
    if item_id:
        return of_item(str(item_id), profile=profile, changes=changes, now=now)
    return {}


def of_item(item_id: str, *, profile: Mapping[str, Any] | None = None,
            changes: Iterable[Mapping[str, Any]] = (), now: float | None = None) -> dict[str, Any]:
    item = next((row for row in (profile or {}).get("projects") or ()
                 if isinstance(row, Mapping) and row.get("id") == item_id), None)
    if isinstance(item, Mapping) and body_item(item):
        return {STARTED_BY: f"item:{item_id}", WORDS: f"started by the Body's own ladder item {item_id}"}
    at = written_at(changes, project=item_id)
    return {STARTED_BY: f"item:{item_id}", **({WRITTEN_AT: at} if at else {}),
            WORDS: f"started by your ladder item {item_id}" + (f" (written {_ago(at, now)} ago)" if at else "")}


def of_instinct(kind: str) -> dict[str, Any]:
    return {STARTED_BY: f"instinct:{kind}", WORDS: f"started by the Body's own instinct: {kind} (no rule of yours)"}


def written_at(changes: Iterable[Mapping[str, Any]], *, field: str | None = None,
               project: str | None = None) -> str | None:
    """When the Agent last wrote this profile field or this item, from the change rows (newest last)."""
    for row in reversed(list(changes or ())):
        if not isinstance(row, Mapping):
            continue
        if (field is not None and field in (row.get("fields") or ())) or (project is not None and row.get("project") == project):
            return str(row.get("at") or "") or None
    return None


def _rule(choice: str, facts: Mapping[str, Any], *, item: str | None,
          changes: Iterable[Mapping[str, Any]], now: float | None) -> dict[str, Any]:
    number = choice.removeprefix(rq.RULE_PREFIX)
    out: dict[str, Any] = {STARTED_BY: f"rule:{number}"}
    rules = rq.agent_rules(facts)
    index = int(number) - 1 if number.isdigit() else -1
    rule = rules[index] if 0 <= index < len(rules) else None
    if rule is None:
        out[WORDS] = f"started by your rule {number}"
        return out
    when = " ".join(str(rule.get("when") or "").split())[:120]
    if index >= len(rq.own_rules(facts)):
        out[WORDS] = f'started by rule {number}, a standing rule of a Skill you loaded ("{when}")'
        return out
    at = written_at(changes, project=item) if item else written_at(changes, field="rules")
    if at:
        out[WRITTEN_AT] = at
    whose = f"your ladder item {item}'s rule" if item else "your rule"
    out[WORDS] = f'started by {whose} {number} ("{when}"' + (f", written {_ago(at, now)} ago)" if at else ")")
    return out


def _ago(at: str, now: float | None) -> str:
    try:
        then = calendar.timegm(time.strptime(at, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return "some time"
    seconds = max(0, int((time.time() if now is None else now) - then))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"
