"""The Agent's reasoning effort, chosen by the mechanism from the Body's state at each model request.

Two levels. The Agent never picks one, and the provider's base setting does not either:
  deep   the Body executes the Agent's plan: a step actually runs. Nobody waits
         on a long thought, so the Agent plans with its whole depth;
  short  the Body has no active step (even when alternatives exist), or a
         protective action or held wait runs, or the last request gave no answer. The request's task is to give the Body something to do now.
The choice is made again before every request a turn makes: a turn that starts short because the Body waits goes
deep from the first request after its call gave the Body work. Only the effort changes, never the model or the
prompt, so the cached prefix stays the same. A request, once sent, runs to its answer at the effort it started with:
a change in the Body while it is in flight is read by the turn's next request.

A ledger the Agent wrote in a short request gets one deep turn of its own: when that turn ends and the Body
works, the mechanism asks for a planning turn, once per write. A turn whose first request runs deep is such a turn.

Inputs are the runtime's facts, each read from its one source: whether a protective action runs
(BodyLoop.running_protection), what the Body is doing for the Agent (AgentRuntime.work_now: the live run of its
steps and program waits) and the revision of the ledger the Agent last wrote (LifeStore changes).
"""
from __future__ import annotations

import contextlib
import dataclasses
import os
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Any

from agents import Model, ModelSettings
from openai.types.shared import Reasoning

from minebot.app.config import REASONING_EFFORTS
from minebot.app.fact_view import FREE_WAIT, HELD_WAIT, WORKING
from minebot.app.life_profile import body_item

ENV_DEEP = "MINEBOT_AGENT_EFFORT_DEEP"
ENV_SHORT = "MINEBOT_AGENT_EFFORT_SHORT"
# Medium when the Body executes the plan; low when the Body waits on the Agent or protects itself.
DEFAULT_DEEP = "medium"
DEFAULT_SHORT = "low"
RECOVERY_OUTPUT_LIMIT = 4096

DEEP, SHORT = "deep", "short"

# Who writes the ledger for the Agent: its own writes and the plans it delegates (life_profile.WORK_AUTHOR).
AGENT_AUTHORS = frozenset({"agent", "agent_work"})


@dataclass(frozen=True)
class BodyNow:
    """The Body's state when a request starts: a protective action runs; body_work_state's word;
    plan_before_death: the Body died after the Agent last wrote its ledger, so the plan it
    works from was made for the Body as it was before the death."""
    protecting: bool
    work: str
    plan_before_death: bool = False
    unanswered: bool = False

    @property
    def holding_wait(self) -> bool:
        return self.work == HELD_WAIT


@dataclass(frozen=True)
class EffortChoice:
    kind: str
    why: str


@dataclass(frozen=True)
class EffortLevels:
    deep: str
    short: str

    def for_kind(self, kind: str) -> str:
        return self.deep if kind == DEEP else self.short


def _level(env: Mapping[str, str], name: str, default: str) -> str:
    value = (env.get(name) or "").strip().lower()
    return value if value in REASONING_EFFORTS else default


def levels_from(env: Mapping[str, str] | None = None) -> EffortLevels:
    env = os.environ if env is None else env
    return EffortLevels(_level(env, ENV_DEEP, DEFAULT_DEEP), _level(env, ENV_SHORT, DEFAULT_SHORT))


def choose_effort(body: BodyNow) -> EffortChoice:
    if body.protecting:
        return EffortChoice(SHORT, "a protective or fight action runs: the Body needs an answer now")
    if body.unanswered:
        return EffortChoice(SHORT, "the previous request returned no text or tool call")
    if body.work == FREE_WAIT:
        return EffortChoice(SHORT, "a program is waiting with the Body free")
    if body.holding_wait:
        return EffortChoice(SHORT, "a program holds the Body waiting for a condition")
    if body.work != WORKING:
        return EffortChoice(SHORT, f"no executing step confirmed ({body.work})")
    if body.plan_before_death:
        return EffortChoice(SHORT, "the Body died after the plan it works from was written: say what it does now")
    return EffortChoice(DEEP, "the Body executes the plan")


def _agent_writes(record: Any) -> list[tuple[float, Mapping[str, Any]]]:
    """The life profile's change rows by AGENT_AUTHORS, each with its time in epoch seconds."""
    changes = record.get("changes") if isinstance(record, Mapping) else None
    writes = []
    for row in changes or ():
        if isinstance(row, Mapping) and row.get("author") in AGENT_AUTHORS:
            try:
                writes.append((datetime.strptime(str(row.get("at")), "%Y-%m-%dT%H:%M:%SZ")
                               .replace(tzinfo=timezone.utc).timestamp(), row))
            except ValueError:
                continue
    return writes


def _before(written: float | None, died_at: float) -> bool:
    """Written before the death, or never: rows keep whole seconds, so a write in the death's own second
    counts as after it."""
    return written is None or written + 1 <= died_at


def plan_before_death(record: Any, died_at: float | None) -> bool:
    """The Body died after the Agent's newest ledger write; False with no death."""
    if died_at is None:
        return False
    return _before(max((at for at, _row in _agent_writes(record)), default=None), died_at)


@dataclass(frozen=True)
class HeldPlan:
    """The Agent's own ladder items (ids) the Body died after, each last written by the Agent before the death."""
    items: frozenset[str] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.items)


def held_by_death(record: Any, died_at: float | None) -> HeldPlan:
    """Each of the Agent's ladder items waits until the Agent writes that item after the death (a change row
    naming it, project). The Body's items and the profile rules are not held."""
    if died_at is None or not isinstance(record, Mapping):
        return HeldPlan()
    items: dict[str, float] = {}
    for at, row in _agent_writes(record):
        # Rows are kept newest last: the latest write of each item wins.
        if row.get("project"):
            items[str(row["project"])] = at
    profile = record.get("profile") if isinstance(record.get("profile"), Mapping) else {}
    held = frozenset(str(item["id"]) for item in profile.get("projects") or ()
                     if isinstance(item, Mapping) and item.get("id") and not body_item(item)
                     and _before(items.get(str(item["id"])), died_at))
    return HeldPlan(held)


def agent_revision(record: Any) -> int:
    """The newest ledger revision the Agent wrote, from the life profile's changes; 0 when none is kept."""
    changes = record.get("changes") if isinstance(record, Mapping) else None
    return max((int(row.get("revision") or 0) for row in changes or ()
                if isinstance(row, Mapping) and row.get("author") in AGENT_AUTHORS), default=0)


class EffortRouter:
    """Picks each request's effort and remembers a ledger written in a short request until a deep turn has had it.

    body_now and ledger_revision read the runtime's facts when called; emit is the trace's."""

    def __init__(self, body_now: Callable[[], BodyNow], ledger_revision: Callable[[], int],
                 emit: Callable[..., None], levels: EffortLevels | None = None) -> None:
        self.body_now, self.ledger_revision, self.emit = body_now, ledger_revision, emit
        self.levels = levels or levels_from()
        self._seen = ledger_revision()
        self._last: str | None = None
        self._turn_requests = 0
        self.output_limit: int | None = None
        self.written_short: int | None = None
        self._planned_for: int | None = None

    def _note_writes(self) -> None:
        """A ledger write since the previous request came from that request's tool calls."""
        revision = self.ledger_revision()
        if revision > self._seen and self._last == SHORT:
            self.written_short = revision
        self._seen = max(self._seen, revision)

    def turn_started(self) -> None:
        self._turn_requests = 0

    def request(self) -> str:
        """The effort of the request about to be sent."""
        self._note_writes()
        body = self.body_now()
        choice = choose_effort(body)
        self.output_limit = None
        if body.unanswered:
            self.output_limit = RECOVERY_OUTPUT_LIMIT
        self._turn_requests += 1
        if self._turn_requests == 1 and choice.kind == DEEP:
            # A turn that begins while the Body works is a deep planning turn: it reads the whole ledger.
            self.written_short = None
        self._last = choice.kind
        effort = self.levels.for_kind(choice.kind)
        self.emit("agent_effort", effort=effort, chosen=choice.kind, why=choice.why, work=body.work,
                  protecting=body.protecting, request=self._turn_requests, written_short=self.written_short,
                  plan_before_death=body.plan_before_death, output_limit=self.output_limit)
        return effort

    def turn_ended(self) -> int | None:
        """The ledger revision a planning turn should now review, once per write; None when none is due."""
        self._note_writes()
        self._last = None
        due = self.written_short
        if due is None or due == self._planned_for:
            return None
        body = self.body_now()
        if choose_effort(body).kind != DEEP:
            return None
        self._planned_for = due
        return due


def _with_effort(settings: ModelSettings, effort: str) -> ModelSettings:
    reasoning = (Reasoning(effort=effort) if settings.reasoning is None
                 else settings.reasoning.model_copy(update={"effort": effort}))
    return dataclasses.replace(settings, reasoning=reasoning)


class EffortModel(Model):
    """The Agent's model with each request at the effort the router picks as the request starts.

    The SDK hands every request the turn's settings, the provider's base effort in them; the router's level
    replaces that effort. After a silent answer the next request also has a smaller output budget.
    Each request is sent once and awaited to its answer."""

    def __init__(self, model: Model, router: EffortRouter) -> None:
        self.model, self.router = model, router
        # RuntimeHooks reads this after the SDK has handed the request to the
        # model.  It is deliberately request-local metadata, never a choice
        # exposed to the Agent.
        self.last_effort: str | None = None

    def _settings(self, settings: ModelSettings) -> ModelSettings:
        effort = self.router.request()
        self.last_effort = effort
        limit = getattr(self.router, "output_limit", None)
        if limit is not None:
            settings = dataclasses.replace(settings, max_tokens=min(settings.max_tokens or limit, limit))
        return _with_effort(settings, effort)

    async def get_response(self, system_instructions, input, model_settings, *args, **kwargs):  # type: ignore[no-untyped-def]
        return await self.model.get_response(system_instructions, input, self._settings(model_settings),
                                             *args, **kwargs)

    def stream_response(self, system_instructions, input, model_settings, *args, **kwargs):  # type: ignore[no-untyped-def]
        async def events():  # type: ignore[no-untyped-def]
            # The effort is picked when the stream is first read, which is when the request starts.
            stream = self.model.stream_response(system_instructions, input, self._settings(model_settings),
                                                *args, **kwargs)
            async with contextlib.aclosing(stream):
                async for event in stream:
                    yield event

        return events()

    async def close(self) -> None:
        await self.model.close()

    def get_retry_advice(self, request):  # type: ignore[no-untyped-def]
        return self.model.get_retry_advice(request)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.model, name)


__all__ = ["AGENT_AUTHORS", "BodyNow", "EffortChoice", "EffortLevels", "EffortModel", "EffortRouter", "HeldPlan",
           "agent_revision", "held_by_death", "choose_effort", "levels_from", "DEEP", "SHORT"]
