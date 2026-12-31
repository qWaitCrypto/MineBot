"""Wake facts said as a player reads them.

What reaches the Agent between its turns (a Body event, a plan that ended, a reflex result, the plan ends
it was not woken for) is written by programs for programs: ids, hashes, observation handles, projection
records, supervision evidence, the path-finder's goal, the whole inventory again. The Agent reads each
fact in its history until the next compaction. What it needs from one is what happened, the result and
why, what changed in the inventory, and where. A fact is said that way here:

- a program's own record of the fact is left out: ids and hashes, observation and trace references,
  projection and omitted-field records, when a record was written, sequence numbers, signatures,
  runtime and decision bookkeeping, supervision evidence and the path-finder's goal. Work the Agent
  acts on is named by its ladder item, the call a fact answers by its call id, and the program it is about
  by its program id;
- a whole inventory is left out: STATE says the inventory as it is now, and what a piece of work changed
  stays as inventory_change;
- of a plan tree, which is the plan as written, only its goal; how the plan ran is in its ended record;
- a part said once is not said again (a value a nested record shares with a record around it is said
  with the outer one), and an empty value is not said;
- positions are said to the block, other fractions to two decimals, text on one line;
- what is left is said as "key: value" pairs, a nested key after its parent's with a dot, the items of a
  list of records each in brackets.
"""
from __future__ import annotations

import ast
import json
import math
from collections.abc import Mapping
from typing import Any

# A program's own record of a fact, never what happened: under which number and when it was written down,
# what it was checked with, how it was stored, the limits a tool ran under, the Decision's own reading and
# the hand-off record the Decision kept.
RECORD_KEYS = frozenset({
    "approach_key", "baritone_goal", "bot", "budget", "complete", "created_at", "decision_facts",
    "direct_call_handoff", "ended_reading", "evidence", "evidence_cursor", "fingerprint", "generation",
    "language", "native_epoch", "node", "projection", "queryable", "report", "seq", "signature", "signatures",
    "started_at", "supervision", "supervision_context", "tick", "tree_complete", "updated_at", "wake",
})
RECORD_SUFFIXES = ("_id", "_ids", "_hash", "Handle", "Ref")
# The plan as the Agent wrote it is in its own call; of it only what it was for is said.
WRITTEN = {"tree": "goal"}
RECORD_PREFIXES = ("_", "omitted")
# A whole inventory: STATE says it as it is now.
SNAPSHOT_KEYS = frozenset({"inventory", "inventory_counts"})
# The id of the call a fact answers: the Agent's own calls are in its history under it.
CALL_KEYS = ("tool_call_id", "call_id")
# The id of the Agent's program a fact is about: its receipt, its status and its later results all name it.
PROGRAM_KEY = "program_id"
# A part said once is checked for again only when it is at least this long.
REPEAT_CHARS = 40


def _record(key: str) -> bool:
    if key == PROGRAM_KEY:
        return False
    return key in RECORD_KEYS or key.startswith(RECORD_PREFIXES) or key.endswith(RECORD_SUFFIXES)


def _number(value: Any) -> Any:
    if isinstance(value, float) and math.isfinite(value):
        rounded = round(value, 2)
        return int(rounded) if rounded.is_integer() else rounded
    return value


def _position(value: Any) -> bool:
    return (isinstance(value, list) and len(value) == 3
            and all(isinstance(part, (int, float)) and not isinstance(part, bool) for part in value))


def _step_with_report(step: Any, reports: list) -> Any:
    """Keep the step outcome and point to the exact evidence the Agent printed."""
    failure = step.get("failure") if isinstance(step, Mapping) else None
    if not isinstance(failure, dict) or len(str(failure)) < REPEAT_CHARS:
        return step
    for report in reports:
        if not isinstance(report, Mapping) or "line" not in report:
            continue
        said = report.get("said")
        for part in said if isinstance(said, list) else (said,):
            if isinstance(part, dict) and (part == failure or part.get("failure") == failure):
                return {**step, "failure": f"see report line {report['line']}"}
    return step


def _kept(value: Any, said: set[str], around: tuple[Mapping[str, Any], ...] = ()) -> Any:
    """The value without the program's record and without what was said already; None when nothing is left.

    ``around`` are the records this one is nested in, innermost last."""
    if isinstance(value, Mapping):
        out = {}
        for key, inner in value.items():
            key = str(key)
            if key == "reports" and PROGRAM_KEY in value and isinstance(inner, list) and inner:
                # These bounded values were explicitly requested by report().
                # User keys and positional nulls are data, even when named like
                # fields on the surrounding runtime record.
                out[key] = json.dumps(inner, ensure_ascii=False, separators=(",", ":"), default=str)
                continue
            if (key == "steps" and PROGRAM_KEY in value and isinstance(inner, list)
                    and isinstance(value.get("reports"), list)):
                inner = [_step_with_report(step, value["reports"]) for step in inner]
            if _record(key) or key in SNAPSHOT_KEYS:
                continue
            if any(key in outer and outer[key] == inner for outer in around):
                continue
            if key in WRITTEN and isinstance(inner, Mapping):
                inner = {WRITTEN[key]: inner.get(WRITTEN[key])}
            inner = _kept(inner, said, (*around, value))
            if inner is not None:
                out[key] = inner
        return out or None
    if isinstance(value, (list, tuple)):
        if _position(list(value)):
            return [math.floor(part) for part in value]
        out = [inner for inner in (_kept(part, said, around) for part in value) if inner is not None]
        if not out:
            return None
        whole = json.dumps(out, ensure_ascii=False, sort_keys=True, default=str)
        if len(whole) >= REPEAT_CHARS:
            if whole in said:
                return None
            said.add(whole)
        return out
    if isinstance(value, str):
        text = " ".join(value.split())
        return text or None
    if value is None:
        return None
    return _number(value)


def _repeats(value: Any, said: set[str]) -> Any:
    """Each record at least REPEAT_CHARS long said once, the first time it comes."""
    if not isinstance(value, dict):
        return value
    out = {}
    for key, inner in value.items():
        if isinstance(inner, dict):
            whole = json.dumps(inner, ensure_ascii=False, sort_keys=True, default=str)
            if len(whole) >= REPEAT_CHARS:
                if whole in said:
                    continue
                said.add(whole)
            inner = _repeats(inner, said)
        out[key] = inner
    return out


def _words(value: Any, prefix: str = "") -> list[str]:
    if isinstance(value, dict):
        return [part for key, inner in value.items() for part in _words(inner, f"{prefix}{key}.")]
    label = prefix[:-1]
    if isinstance(value, list):
        if all(isinstance(part, dict) for part in value):
            text = " ".join("(" + "; ".join(_words(part)) + ")" for part in value)
        elif _position(value):
            text = "[" + ", ".join(str(part) for part in value) + "]"
        else:
            text = ", ".join(_scalar(part) if not isinstance(part, (dict, list)) else "; ".join(_words(part))
                             for part in value)
    else:
        text = _scalar(value)
    return [f"{label}: {text}" if label else text]


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def plain(payload: Any) -> str:
    """A fact's payload said as "key: value" pairs without the program's record of it."""
    kept = _kept(payload, set())
    if isinstance(payload, Mapping):
        call = next((payload[key] for key in CALL_KEYS if isinstance(payload.get(key), str) and payload[key]), None)
        if call:
            kept = {"call_id": call, **(kept or {})}
        if isinstance(kept, dict) and PROGRAM_KEY in kept:
            kept = {PROGRAM_KEY: kept.pop(PROGRAM_KEY), **kept}
    if kept is None:
        return ""
    return "; ".join(_words(_repeats(kept, set())))


# What a tool result keeps of its own record only when part of it was left out: the handle to read the
# rest by and the record of what was left out.
OBSERVATION_KEYS = ("observationHandle", "projection")


def tool_output_seen(item: Any) -> Any:
    """A tool result as the model reads it, without the record that tells it nothing.

    Each result carries a trace reference (the call id again), and an observation handle and projection
    record for reading what its projection left out. When nothing was left out, neither has anything to
    offer. The stored conversation keeps the whole result; this is a pure function of the item, so the
    same result reads the same in every request.
    """
    if not isinstance(item, Mapping) or item.get("type") != "function_call_output":
        return item
    text = item.get("output")
    if not isinstance(text, str) or not text.startswith("{"):
        return item
    try:
        result = ast.literal_eval(text)  # the SDK writes a tool's dict result as its Python repr
        written = str
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        try:
            result = json.loads(text)
        except ValueError:
            return item

        def written(value: Any) -> str:
            return json.dumps(value, ensure_ascii=False)
    if not isinstance(result, dict):
        return item
    shown = dict(result)
    if shown.get("traceRef") == item.get("call_id"):
        shown.pop("traceRef")
    projection = shown.get("projection")
    if isinstance(projection, Mapping) and not projection.get("omittedFieldCount") and not projection.get(
            "omittedFields"):
        for key in OBSERVATION_KEYS:
            shown.pop(key, None)
    if shown == result:
        return item
    return {**item, "output": written(shown)}


def fact_message(label: str, payload: Any) -> str:
    """The message one wake fact is to the Agent: its label, then the fact said plainly."""
    return f"{label}: {plain(payload)}"


__all__ = ["fact_message", "plain", "tool_output_seen"]
