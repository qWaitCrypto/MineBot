"""A result says something about the world; here it is checked once, as it comes back.

Two kinds of speaker, one event shape (world_record.contradiction_event), one trace event ("contradiction"):

* kind "claim": a Body tool result that carries claim_check (the Body checked its own conclusion against the
  world when it ended: arrived, placed, sealed, collected, cleared, spawn_set). holds false is a contradiction;
  {error} means the check could not be made and is traced as claim "claim_check_error". The result itself is
  never changed: the Agent and Decision read what the Body said, and the count says how often it was wrong.
* kind "layer": a conclusion a Python layer draws from a result (the Body is away, safe, sealed in) that the
  exposure facts of that moment contradict: a source can still act on the Body's cell within the horizon.
  Both sides are named. Exposure is read only through exposure.py; a reading that is unknown (stale, none)
  says nothing, it is never taken for "nobody".
"""
from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any, Mapping, Sequence

from minebot.app import fact_view
from minebot.contract import exposure

CLAIM_CHECK = "claim_check"
CLAIM_CHECK_ERROR = "claim_check_error"
# A result seen by two observers (the call supervisor and the runner) is one event.
REPEAT_WINDOW_S = 5.0
KEPT = 64

# The conclusions of Python layers, by tool: (claim, what the layer says, which exposure it must meet).
AWAY = "away"
SAFE = "safe"
SEALED = "sealed"
_AWAY_REASONS = frozenset({"away"})
_ESCAPE_TOOLS = frozenset({"dig_down", "dig_up", "pillar_up"})


def result_payload(result: Any) -> Mapping[str, Any] | None:
    to_payload = getattr(result, "to_payload", None)
    payload = to_payload() if callable(to_payload) else result
    return payload if isinstance(payload, Mapping) else None


def claim_check_of(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The Body's own check of its conclusion, where a completed result carries it (the result's metrics)."""
    for holder in (payload, payload.get("metrics")):
        found = holder.get(CLAIM_CHECK) if isinstance(holder, Mapping) else None
        if isinstance(found, Mapping):
            return found
    return None


def _pos_of(fact: Any) -> Any:
    if isinstance(fact, Mapping):
        for key in ("cell", "pos", "at", "target"):
            if isinstance(fact.get(key), (list, tuple)):
                return fact[key]
    return None


def claim_events(tool: str, payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What the Body's claim_check says against the result it came with: nothing when it holds."""
    check = claim_check_of(payload)
    if check is None:
        return []
    if check.get("error") is not None:
        why = str(check["error"])[:300]
        return [fact_view.contradiction_event(
            "claim", record={"says": f"{tool} completed", "source": "body_result"},
            perceived={"says": f"the claim check could not be made: {why}", "source": CLAIM_CHECK},
            claim=CLAIM_CHECK_ERROR, why=why, tool=tool)]
    if check.get("holds") is not False:
        return []
    claim = str(check.get("claim") or "")
    why = str(check.get("why") or "")
    return [fact_view.contradiction_event(
        "claim", pos=_pos_of(check.get("fact")),
        record={"says": f"{tool} completed: {claim}", "source": "body_result"},
        perceived={"says": why, "source": CLAIM_CHECK, "tick": check.get("tick")},
        claim=claim, why=why, tool=tool, fact=check.get("fact"),
        words=f"The {tool} result said {claim}, yet {why.strip().rstrip('.')}." if why.strip() else None)]


def layer_conclusion(tool: str, params: Mapping[str, Any] | None, payload: Mapping[str, Any]) -> tuple[str, str] | None:
    """(claim, what the layer concludes) when this result ends as a conclusion about safety; else None."""
    if payload.get("success") is not True:
        return None
    reason = str(payload.get("reason") or "")
    if tool == "move_away" and reason in _AWAY_REASONS:
        return AWAY, f"move_away ended {reason}: the Body is away"
    # Height and depth are construction outcomes. Only a positive exposure check
    # claims that the requested damage limit held on arrival.
    metrics = payload.get("metrics")
    if tool in _ESCAPE_TOOLS and isinstance(metrics, Mapping) and metrics.get("until_met") is True:
        return SAFE, f"{tool} met the requested exposure limit"
    if tool == "shelter_in_place" and str((params or {}).get("action") or "seal") == "seal" and reason == "shelter_sealed":
        return SEALED, "shelter_in_place ended sealed: nothing reaches the Body inside"
    return None


# What each layer conclusion says in the plain sentence of a contradiction, and what each way does to a place.
_SAYS = {AWAY: "the Body is away", SAFE: "the exposure limit held", SEALED: "sealed"}
_WAY_VERBS = {"melee": "strike", "blast": "blast", "shot": "shoot at", "place": "hurt"}


def layer_words(tool: str, claim: str, reaching: Sequence[exposure.Source]) -> str:
    """The contradiction as one sentence of what was claimed and what is true: no verdict, only the two facts."""
    soonest = reaching[0]
    name = soonest.name.removeprefix("minecraft:").replace("_", " ")
    more = len(reaching) - 1
    also = f" (and {more} more can)" if more > 0 else ""
    return (f"The {tool} result said {_SAYS.get(claim, claim)}, yet the {name} can {_WAY_VERBS.get(soonest.way, 'hurt')} "
            f"this place in about {soonest.earliest_s:g} s{also}.")


def _until_of(payload: Mapping[str, Any]) -> tuple[float, float] | None:
    """The end condition a result says it was judged on (within_s, max_damage), when it says both."""
    metrics = payload.get("metrics")
    until = metrics.get("until") if isinstance(metrics, Mapping) else None
    if not isinstance(until, Mapping):
        return None
    within, most = until.get("judged_within_s", until.get("within_s")), until.get("max_damage")
    if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in (within, most)):
        return float(within), float(most)
    return None


def _reaching_words(sources: Sequence[exposure.Source]) -> str:
    return "; ".join(f"{source.name} by {source.way} in {source.earliest_s:g} s" for source in sources[:3])


def layer_events(tool: str, params: Mapping[str, Any] | None, payload: Mapping[str, Any],
                 view: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The layer's conclusion against the exposure of the moment it is drawn; nothing when it holds or is unknown."""
    concluded = layer_conclusion(tool, params, payload)
    if concluded is None:
        return []
    claim, says = concluded
    # The Body's own sealed check already said this result's claim false: one contradiction, not two.
    own = claim_check_of(payload)
    if claim == SEALED and own is not None and own.get("holds") is False:
        return []
    # A walk away is judged by the cell it ended in, and on the end condition it was given: no more than
    # max_damage health within within_s seconds (the result's own until); a result that names none is judged
    # on everything that can act within the reading's horizon.
    cell = exposure.sealed_here(view) if claim == SEALED else exposure.here(view)
    if cell is None:
        return []
    until = _until_of(payload) if claim in (AWAY, SAFE) else None
    if until is None:
        reaching, within = cell.reaching(), cell.horizon_s
        if not reaching:
            return []
        why = f"{len(reaching)} source(s) can still act within {within} s"
    else:
        within, most = until
        reaching = cell.within(within)
        health = cell.health_within(within)
        if health <= most:
            return []
        why = (f"{len(reaching)} source(s) can still cost {health:g} health within {within:g} s; "
               f"the call's until allowed {most:g}")
    named = "exposure_sealed_here" if claim == SEALED else "exposure_here"
    return [fact_view.contradiction_event(
        "layer", dimension=view.get("dimension"), pos=cell.cell, seen_at=fact_view.seen_at_of(view),
        record={"says": says, "source": f"{tool} result"},
        perceived={"says": f"{named}: {_reaching_words(reaching)}", "source": named},
        claim=claim, why=why, tool=tool, fact=_compact(view, named), words=layer_words(tool, claim, reaching))]


def harm_events(tool: str, params: Mapping[str, Any] | None, payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A sealed shelter says nothing reaches the Body inside only when no harm went on as it ended: a result
    whose own account of the Body (body_during) says the Body was still being harmed is a contradiction, said
    with its numbers. A seal that could not close the Body in while blazes burned it was chosen again and
    again at a fraction of a heart."""
    concluded = layer_conclusion(tool, params, payload)
    metrics = payload.get("metrics")
    during = metrics.get("body_during") if isinstance(metrics, Mapping) else None
    if concluded is None or concluded[0] != SEALED or not isinstance(during, Mapping) or not during.get("harmed_at_end"):
        return []
    from minebot.app.reflex_question import body_during_words

    measured = body_during_words(during).strip()
    return [fact_view.contradiction_event(
        "layer", record={"says": concluded[1], "source": f"{tool} result"},
        perceived={"says": measured, "source": "body_during"},
        claim=SEALED, why="the Body was still being harmed as the seal ended", tool=tool, fact=dict(during),
        words=f"The {tool} result said {_SAYS[SEALED]}, yet the Body was still being harmed as it ended. {measured}")]


def _compact(view: Mapping[str, Any], key: str) -> Any:
    found = view.get(key)
    return dict(found) if isinstance(found, Mapping) else None


class ResultClaims:
    """Checks every result that comes back, once, and traces what contradicts."""

    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime
        self._seen: OrderedDict[tuple, float] = OrderedDict()

    def _repeat(self, key: tuple) -> bool:
        now = time.monotonic()
        seen = self._seen.get(key)
        self._seen[key] = now
        self._seen.move_to_end(key)
        while len(self._seen) > KEPT:
            self._seen.popitem(last=False)
        return seen is not None and now - seen < REPEAT_WINDOW_S

    def _view(self) -> Mapping[str, Any]:
        """The Body's facts now, read on the calling thread."""
        body = getattr(self.runtime, "body", None)
        return fact_view.reflex_snapshot(body) if body is not None else {}

    def observe(self, tool: str, params: Mapping[str, Any] | None, result: Any) -> list[dict[str, Any]]:
        payload = result_payload(result)
        if payload is None:
            return []
        events = [event for event in claim_events(tool, payload)
                  if not self._repeat(("claim", tool, event.get("claim"), (claim_check_of(payload) or {}).get("tick")))]
        if layer_conclusion(tool, params, payload) is not None:
            view = self._view()
            events += [event for event in layer_events(tool, params, payload, view)
                       if not self._repeat(("layer", tool, event["claim"], event.get("snapshot_seq")))]
        for event in events:
            fact_view.emit_contradiction(self.runtime, event)
        return events

    def observe_harm(self, tool: str, params: Mapping[str, Any] | None, result: Any) -> list[dict[str, Any]]:
        """The result's conclusion against what happened to the Body while it ran (harm_events)."""
        payload = result_payload(result)
        events = harm_events(tool, params, payload) if payload is not None else []
        for event in events:
            fact_view.emit_contradiction(self.runtime, event)
        return events
