"""The one handoff commit point of the control-authority design.

``decide(CommitInput) -> Decision`` is the pure rule where an entry asks before it acts on the Body: a request to
hand on (recompute now or keep it while a handoff runs), a ladder item's start, a dispatch's claim at run_tool and
the legs' resume. It reads only its frozen input: no clock, no I/O, no mutation. The entry acts on what it says.

Every BodyControl.claim, every scheduled physical write and every directed stop spends one identity the commit
point issued (take, commit_write, commit_stop; BodyControl spends it in require_commit). ``set_movement`` is a Body
write whose claim follows ``decide``, every install or replace is a ``LegCommit``, and after each client pause the
legs walk again only on a resume commit ``Legs.ask`` grants.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import asyncio
import contextlib
import math
import threading
import time
from typing import Any, Callable, Iterator, Mapping
from uuid import uuid4

from minebot.app.body_control import Commit, CommitRefused, admission, role_of
from minebot.contract.execution import BODY_SETTINGS as BODY_SETTINGS, writes_body as writes_body

# Lasting client settings: a call that sets the leg mode is a Body write; a call that
# only switches instincts (leave_hurting_places, guard_shots, cushion_falls) is a setting and claims nothing.
LEGS_ENTRY = "client_body_tools.set_movement"
RESUME_ENTRY = "java.setMovement/tickLegs"
LEGS_EVENT = "legs_commit"
# The policy revision of a runtime that never had C (body_constraints.NO_C).
POLICY_REV = 0


def freeze(value: Any) -> Any:
    """A deep, hashable copy: mappings become sorted item tuples, sequences tuples."""
    if isinstance(value, Mapping):
        return tuple(sorted((str(key), freeze(item)) for key, item in value.items()))
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [freeze(item) for item in value]
        return tuple(sorted(items, key=repr)) if isinstance(value, (set, frozenset)) else tuple(items)
    return value


@dataclass(frozen=True)
class Slot:
    holder: str | None = None
    role: str | None = None
    claim_id: str | None = None
    current: str | None = None      # the active work record
    blocked: str | None = None      # why no handoff can start now
    state: str | None = None        # the lease's stop state


@dataclass(frozen=True)
class Claim:
    holder: str
    claim_id: str
    role: str | None = None
    tool: str | None = None
    mutating: bool = True
    evidence: bool | None = None    # the frame answer's danger evidence; None without a frame answer


@dataclass(frozen=True)
class CommitInput:
    entry: str
    now: float
    slot: Slot = Slot()
    selected: str | None = None
    predecessor: str | None = None
    queue: tuple[str | None, ...] = ()
    inflight: tuple[str | None, ...] | None = None   # the request a running handoff serves
    protection: str | None = None
    claim: Claim | None = None
    facts: tuple[tuple[str, Any], ...] = ()

    def fact(self, name: str, default: Any = None) -> Any:
        return next((value for key, value in self.facts if key == name), default)


@dataclass(frozen=True)
class Decision:
    kind: str     # resume settle pending_evidence keep_request recompute start claim read wait deny stop redispatch none
    rid: str | None = None
    pause_point: str | None = None
    sid: str | None = None          # the role taken, or the wait it ends
    remaining: Any = None
    reason: str | None = None
    settled: tuple[tuple[str, str], ...] = ()
    arguments: Mapping[str, Any] | None = None  # a redispatch's arguments, when its counts were sized again

    def payload(self) -> dict[str, Any]:
        return {key: value for key, value in (
            ("kind", self.kind), ("rid", self.rid), ("pause_point", self.pause_point), ("sid", self.sid),
            ("remaining", self.remaining), ("reason", self.reason),
            ("settled", [list(row) for row in self.settled] or None),
            ("arguments", dict(self.arguments) if self.arguments is not None else None)) if value is not None}


NONE = Decision("none")


def decide(inp: CommitInput) -> Decision:
    """The commit point's decision on a frozen input."""
    entry = inp.entry
    if inp.fact("at") == "run_tool":
        return _claim(inp)
    if entry in REQUESTS:
        return _request(inp)
    if entry == "reflex_tools.start_project":
        return _start_project(inp)
    if entry == RESUME_ENTRY:
        return _legs(inp)
    if inp.claim is not None:
        return _claim(inp)
    return Decision("none", reason="no_rule")


# The entries that ask to hand the Body on: a run's end, a lease change, an evidence arrival, E's end.
REQUESTS = frozenset({"reflex_tools._continue_work", "reflex_tools.protection_released",
                      "reflex_tools.observation_arrived", "reflex_tools.protection_ended"})

def _request(inp: CommitInput) -> Decision:
    """A request to hand on: recompute now, or keep it while a handoff is in flight."""
    if inp.slot.blocked:
        return Decision("none", reason=inp.slot.blocked)
    if inp.entry == "reflex_tools.observation_arrived" and not inp.fact("deferred"):
        return Decision("none", reason="not_deferred")
    if inp.inflight is not None:
        if inp.selected in inp.inflight or inp.selected in inp.queue:
            return Decision("none", rid=inp.selected, reason="busy")
        return Decision("keep_request", rid=inp.selected, reason="handoff_in_flight")
    return Decision("recompute", rid=inp.selected)


def _start_project(inp: CommitInput) -> Decision:
    if inp.fact("live") or not inp.fact("loop"):
        return Decision("none", reason="busy")
    if inp.fact("parked") is not None:
        return Decision("recompute", rid=inp.fact("parked"), sid=inp.predecessor)
    return Decision("start", rid=inp.fact("project"), sid=inp.predecessor)


def _claim(inp: CommitInput) -> Decision:
    """A dispatch's claim at run_tool: reads claim nothing, and the role follows the answer's evidence,
    not the path that runs it."""
    claim = inp.claim
    assert claim is not None
    if not claim.mutating:
        return Decision("read")
    if inp.fact("scope") is not None:
        # C refuses this ordinary call (body_constraints.judge): a block, not a claim and not a failure.
        return Decision("deny", "claim", reason=inp.fact("scope"))
    holder, role = claim.holder, claim.role
    if claim.evidence is False and holder == "threat":
        holder, role = "life", None
    role = role_of(holder, role)
    if inp.slot.claim_id == claim.claim_id and inp.slot.holder not in (None, "none", "unknown"):
        return Decision("claim", "claim", sid=role if claim.role is not None else (inp.slot.role or role))
    verdict = admission(role, inp.slot.role) if role is not None else "take"
    if verdict in ("wait", "queue") and holder == "life":
        return Decision("deny", "claim", reason="body_busy")
    return Decision("claim", "claim", sid=role)


def _legs(inp: CommitInput) -> Decision:
    """A paused client asks to walk its legs again: only the setting committed now, at the policy revision
    it bound, once per pause, and only while the Body is free for the work that set it (no protection running,
    no stop pending or unknown, the slot empty or held by the claim that installed the setting). An old
    setting, one lost (death, disconnect, its end) or a replayed ask stays paused."""
    asked, current = inp.selected, inp.fact("current")
    if current is None:
        return Decision("deny", asked, reason=inp.fact("lost") or "no_setting")
    if asked != current:
        return Decision("deny", asked, reason="old_setting")
    if inp.fact("policy_rev") != inp.fact("policy_rev_now"):
        # C changed since the setting was committed: tightened or loosened, the legs are chosen again.
        return Decision("deny", asked, reason="policy_changed")
    if inp.fact("granted"):
        return Decision("deny", asked, reason="replayed")
    lease = inp.fact("lease")
    if (inp.fact("protection") or inp.fact("stop") in ("stopping", "unknown")
            or (lease is not None and lease != inp.fact("installer"))):
        return Decision("deny", asked, reason="body_held")
    return Decision("resume", asked, pause_point=str(inp.fact("pause")))


# The entry a dispatch comes from and the frame answer it carries: set by the entry, read where run_tool
# claims.
ENTRY: ContextVar[tuple[str | None, Any] | None] = ContextVar("commit_entry", default=None)


@contextmanager
def at(entry: str, *, source: Any = None) -> Iterator[None]:
    """Name the entry a dispatch comes from; the frame answer is this entry's own."""
    token = ENTRY.set((entry, source))
    try:
        yield
    finally:
        ENTRY.reset(token)


def pause_point(record: Any) -> str:
    cursor = record.execution
    return f"{cursor.step}@{cursor.source_line}"


def snapshot(runtime: Any, entry: str, **fields: Any) -> CommitInput | None:
    """Freeze what an entry decides on, from in-memory state only; None on a runtime that lacks what is read."""
    try:
        records = getattr(runtime, "work_records", None)
        control = getattr(runtime, "body_control", None)
        lease = control.snapshot() if control is not None else None
        current = records.current if records is not None else None
        loop = getattr(runtime, "body_loop", None)
        finder = getattr(loop, "protection_episode", None) or getattr(loop, "running_protection", None)
        running = finder() if callable(finder) else None
        slot = Slot(getattr(lease, "holder", None), getattr(lease, "role", None), getattr(lease, "claim_id", None),
                    current.id if current is not None else None, fields.pop("blocked", None),
                    getattr(lease, "stop_state", None))
        protection = (str((running[1] or {}).get("choice") or "protection")
                      if isinstance(running, tuple) and len(running) == 2 else None if running is None else "protection")
        return CommitInput(entry, time.time(), slot, protection=protection, **fields)
    except Exception:
        return None


# -- the commit point's identities ------------------------------------------------------------------
# Every BodyControl.claim, every scheduled physical write and every directed stop spends one identity issued
# here (BodyControl.require_write, claim, mark_stopping: one require_commit each). The slot is taken serially
# under the Body's transition lock; a slot that changed between issue and claim refuses the identity as stale
# and the caller commits again on the new slot.


def _issue(control: Any, op: str, entry: str, claim_id: str | None, generation: int | None,
           **fields: Any) -> Commit:
    return control.commits.issue(Commit(f"commit-{uuid4().hex[:12]}", op, entry, claim_id, generation,  # type: ignore[arg-type]
                                        **fields))


def take(control: Any, claim_id: str, *, holder: str = "agent_call", role: str | None = None,
         entry: str = "runner.run_tool", episode: Callable[[], Any] | None = None,
         retain: bool = False) -> Any:
    """The commit point takes the slot for one claim: on the slot as it is now (its generation), under the
    transition lock, and BodyControl.claim spends that identity. Refusals are BodyControl's: a stop under
    way or unknown control (body_control_unknown), another claim holding the Body (body_busy). While E is
    open (episode, the body loop's protection_episode) only protection is admitted, its own steps included:
    an ordinary claim inside E is refused as episode_open."""
    with control.transition_lock:
        if episode is not None and role_of(holder, role) != "protection" and episode() is not None:
            raise control.commits.refuse("claim", None, "episode_open", claim_id=claim_id, holder=holder,
                                         role=role, generation=control.snapshot().generation)
        if retain:
            # A multi-step program keeps its admitted role and generation. Every
            # physical dispatch still spends a separate write after this check.
            held = control.snapshot()
            if (held.holder == holder and (role is None or held.role == role)
                    and control.owns(claim_id, held.generation)):
                return held
        commit = commit_claim(control, entry, claim_id, holder=holder, role=role)
        return control.claim(claim_id, holder=holder, role=role, commit=commit)


def commit_claim(control: Any, entry: str, claim_id: str, *, holder: str = "agent_call",
                 role: str | None = None) -> Commit:
    """One claim identity on the slot as it is now (its generation)."""
    return _issue(control, "claim", entry, claim_id, control.snapshot().generation, holder=holder, role=role)


def commit_write(control: Any, entry: str, claim_id: str | None, generation: int | None) -> Commit:
    """One write identity: the claim and generation the dispatch writes under, and its own dispatch id. A
    later write of the same claim is committed again."""
    return _issue(control, "write", entry, claim_id, generation, dispatch_id=uuid4().hex[:12])


def commit_stop(control: Any, entry: str, dispatch_id: str | None) -> Commit:
    """One directed stop of the claim holding the Body now, its generation and the dispatch in flight."""
    with control.transition_lock:
        held = control.snapshot()
        return _issue(control, "stop", entry, held.claim_id, held.generation, holder=held.holder,
                      dispatch_id=dispatch_id, stop_id=uuid4().hex[:12])


def stop(control: Any, claim_id: str | None = None, *, reason: str | None = None, dispatch_id: str | None = None,
         entry: str = "runner.cancel_active_execution") -> Commit:
    """Commit a directed stop of the Body as held now and raise its barrier; its receipt
    (BodyControl.stop_receipt with this stop_id) lifts it."""
    with control.transition_lock:
        directed = commit_stop(control, entry, dispatch_id)
        control.mark_stopping(claim_id, reason=reason, commit=directed)
        return directed


# One protection episode's own end: a bound of its own, apart from the deadline of the program it took
# the Body from, which only revokes E's return target. Danger is judged again on every frame inside it; this bounds an
# episode whose danger readings never settle, and danger still there after it opens a new episode.
EPISODE_S = 120.0
# The health band an act's no-effect memory is keyed by: two hearts.
HEALTH_BAND_HP = 4.0
# A first step nobody reported: the key says so and never guesses the terrain.
FIRST_STEP_UNKNOWN = "unknown"


@dataclass(frozen=True)
class ActKey:
    """One protective act as bound, with the facts that decide whether it can work now: the act (tool and
    target) and the Body's cell, health band, held item and the act's first step. target is the set of seen creatures
    the act's target names (an alias names the same ones), or, for an act with no target, its arguments as one call.

    first_step is the client's fact for the act's first step, FIRST_STEP_UNKNOWN without one. It is read from the Body
    facts at `<plan>.first_step`, where <plan> is the mapping rq.protection_plan reads for the act: `escape` for a run
    from the hostiles (move_away), `shelter` for a seal (shelter_in_place). The result shape there is one mapping
    naming the first edge:

        {"from": [x, y, z], "to": [x, y, z], "movement": "MovementAscend", ...}

    The key holds it frozen (commit_next.freeze: sorted item tuples) and compares it whole, by equality: two acts from
    the same cell with equal first_step share one edge (blocked_by). So only what names the edge and its blocking
    belongs inside it (cells, movement type, what blocks it at the feet); a reading that changes on every tick (path
    position, progress, ticks left) belongs beside it in the plan, or every reading would look like a new first step.
    payload() gives it back as a dict."""
    tool: str
    target: Any
    cell: tuple[int, int, int] | None
    band: int | None
    held: str | None
    first_step: Any = FIRST_STEP_UNKNOWN

    FACTS = ("cell", "band", "held", "first_step")

    def same_act(self, other: "ActKey") -> bool:
        if self.tool != other.tool:
            return False
        if isinstance(self.target, frozenset) and isinstance(other.target, frozenset):
            return bool(self.target & other.target)
        return self.target == other.target

    def changed(self, other: "ActKey") -> tuple[str, ...]:
        """The deciding facts that differ between the two."""
        return tuple(name for name in self.FACTS if getattr(self, name) != getattr(other, name))

    def blocked_by(self, proven: "ActKey") -> bool:
        """This act would only repeat one proven without effect: the same act under the same deciding facts, or any
        act from the same cell whose known first step is the one proven blocked (another shell on the same edge)."""
        if self.same_act(proven) and not self.changed(proven):
            return True
        return (self.first_step != FIRST_STEP_UNKNOWN and self.first_step == proven.first_step
                and self.cell == proven.cell)

    def payload(self) -> dict[str, Any]:
        target = sorted(self.target) if isinstance(self.target, frozenset) else self.target
        step = dict(self.first_step) if isinstance(self.first_step, tuple) else self.first_step
        return {"tool": self.tool, "target": target, "cell": list(self.cell) if self.cell else None,
                "band": self.band, "held": self.held, "first_step": step}


@dataclass
class Episode:
    """E: one per protection episode, from its begin to its end, whichever protection entry acts in it.
    Its return token names the work it took the Body from (or nothing), fixed at its begin and settled exactly once;
    the program's own deadline can only revoke it (return_to becomes None). deadline (monotonic) is E's own end.
    no_effect holds the acts that ran without a first effect. Repeating one requires a fresh choice on that evidence.
    escalated holds the causes it already put to the Agent as persistent ineffective protection. holds counts
    the protection entries acting in it: it ends when the last lets go."""
    episode_id: str
    return_to: str | None
    claim_id: str | None
    outcome: str | None = None
    deadline: float | None = None
    holds: int = 0
    revoked: str | None = None
    no_effect: list[ActKey] = field(default_factory=list)
    failed_calls: dict[ActKey, str] = field(default_factory=dict)
    escalated: set[str] = field(default_factory=set)
    # Latest call for a new plan in this episode. Compare with the request's STATE, not the
    # arrival of its answer: a program already being written cannot answer a later request.
    agent_asked_at: float | None = None
    # Only an order already at this episode's admission boundary can outlive
    # an automatic failure report. A new explicit replan revokes it.
    waiting_order: str | None = None
    # Options a question in E withheld, each with the act proven without effect that withheld it, until one is offered
    # again (a deciding fact changed): that return is said once (result_option_reoffered and the like).
    held_back: dict[str, ActKey] = field(default_factory=dict)

    started_at: float | None = None

    OUTCOMES = ("resume", "delivered", "settled", "superseded", "blocked", "no_target")

    def resolve(self, outcome: str) -> bool:
        """Settle the token; False when it was settled before (the end adapter is told once)."""
        if outcome not in self.OUTCOMES:
            raise ValueError(f"unknown episode outcome: {outcome!r}")
        if self.outcome is not None:
            return False
        self.outcome = outcome
        return True

    def left(self, now: float) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - now)

    def revoke(self, why: str) -> bool:
        """The return target is gone (the program's deadline passed); False when there was none to revoke."""
        if self.return_to is None or self.outcome is not None:
            return False
        self.return_to, self.revoked = None, why
        return True

    def remember(self, act: ActKey) -> bool:
        """An act ran in E without a first effect; False when it was already known."""
        if act in self.no_effect:
            return False
        self.no_effect.append(act)
        return True

    def withheld(self, act: ActKey) -> ActKey | None:
        """The act proven without effect that this one would only repeat, or None."""
        return next((proven for proven in self.no_effect if act.blocked_by(proven)), None)

    def escalate(self, cause: str) -> bool:
        """Put persistent ineffective protection to the Agent once per cause in E."""
        if cause in self.escalated:
            return False
        self.escalated.add(cause)
        return True

    def note_agent_asked(self, at: float, *, waiting_order: str | None = None) -> None:
        """Record that protection asked the Agent for another plan in this episode."""
        self.agent_asked_at = at
        self.waiting_order = waiting_order


def episode_outcome(episode: Episode, records: Any) -> str:
    """How E's token is settled at the episode's end, from the work record it would hand back to."""
    if episode.return_to is None or records is None:
        return "no_target"
    if records.current is not None and records.current.id == episode.return_to:
        return "delivered"
    if any(row.id == episode.return_to for row in records.suspended):
        return "resume"
    ended = records.terminal(episode.return_to)
    return "superseded" if getattr(ended, "result", None) == "replaced" else "settled"


# -- one hand-back of a stopped step --------------------------------------------------------------
# A step a stop took the Body from and protection handed back ("repeat") goes on by one decision, wherever it is
# resumed (a program's step, a ladder item's resumed call, a direct call): its stack still live, the loan it ran on
# still lent, the old dispatch's stop matched; then, for an absolute goal, a sample of the Body newer than any it had
# when the step came back, in the same life. On that sample an arrival settles the step, and a step not there is sent
# again from where the Body stands, under C, with what is left of its own deadline. A step that cannot go on is told
# why as its result; a stack replaced or ended gets nothing.
HANDBACK_EVENT = "handback"
# The steps whose goal is a world cell: their result is decided again on where the Body is after the stop.
ABSOLUTE = frozenset({"move_to"})
# How long a hand-back waits for the stop's receipt and a new sample: two client snapshots (body_constraints.WATCH_S,
# M). Past it the step is told position_unverified or control_unknown, never held.
SAMPLE_WAIT_S = 2.0
SAMPLE_POLL_S = 0.05


@dataclass(frozen=True)
class Goal:
    """An absolute walking destination, a cell or a column and its arrival radius."""
    tool: str
    cell: tuple[int, int, int] | tuple[int, int]
    radius: float = 0.0

    @classmethod
    def of(cls, tool: str, arguments: Mapping[str, Any]) -> "Goal | None":
        from minebot.app.body_constraints import target_of
        from minebot.game.navigation import GoalXZ
        # Standing in the entrance cannot prove a dimension change.
        if tool not in ABSOLUTE or arguments.get("through_portal") is True:
            return None
        radius = arguments.get("radius")
        radius = int(radius) if type(radius) in (int, float) and math.isfinite(radius) and radius > 0 else 0
        cell = target_of(arguments)
        if arguments.get("xz") is not None:
            column = GoalXZ.from_pair(arguments["xz"], radius=radius)
            if column is None or arguments.get("pos") is not None:
                return None
            return cls(tool, (column.x, column.z), radius)
        return cls(tool, cell, radius) if cell is not None else None

    def reached(self, cell: tuple[int, int, int]) -> bool:
        position = (cell[0], cell[2]) if len(self.cell) == 2 else cell
        return math.dist(position, self.cell) <= self.radius


@dataclass(frozen=True)
class Sample:
    """One reading of where the Body stands: its foot cell, dimension, the client's sample time and the life it is in."""
    cell: tuple[int, int, int] | None
    dimension: str | None
    version: float | None
    scope: Any = None

    @classmethod
    def of(cls, facts: Any, scope: Any = None) -> "Sample | None":
        from minebot.app.body_constraints import foot_cell
        if not isinstance(facts, Mapping) or not facts:
            return None
        at = facts.get("sampled_at_ms")
        version = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None
        dimension = facts.get("dimension")
        return cls(foot_cell(facts.get("position", facts.get("pos"))), dimension if isinstance(dimension, str) else None,
                   version, scope)


# -- an effect that cannot be undone ---------------------------------------------------------
# A step whose effect cannot be undone (an item moved, a block placed, an item eaten) goes on after a stop only on
# what its own dispatches are known to have done. Each dispatch is known by its transaction's end (WorkRecordStore:
# returned, or raised) and by the native receipts it reported on the way. A dispatch still running is waited for at
# most SAMPLE_WAIT_S; past that, one that raised, or a receipt that is not complete, tells the step effect_unknown and
# nothing is sent again. A step sent in another dimension than the Body is in now is told context_changed. A family
# with no receipt (craft) is never verified: it goes on only on a total the bag is read for again (fill).
FAMILIES = {"transfer_container_item": "container", "take_items": "container", "place_block": "place",
            "consume_item": "consume", "craft_item": "craft"}
# The receipt event each migrated family reports; a family not here has no receipt.
RECEIPT_EVENTS = {"container": "storage_settled", "place": "place_settled", "consume": "consume_settled"}


@dataclass(frozen=True)
class Effect:
    """What one step's dispatches are known to have done. running: one has not ended; raised: one ended without its
    transaction returning; receipts: the family receipts they reported; dimensions: where they were sent."""
    family: str
    running: bool = False
    raised: bool = False
    receipts: tuple[Mapping[str, Any], ...] = ()
    dimensions: tuple[str, ...] = ()

    def state(self) -> str:
        """running; unknown (what was done cannot be told); landed (its receipts show the effect done); open (its
        receipts show what was done, and the rest may be sent: a container's is sized by fill)."""
        if self.running:
            return "running"
        if self.raised or self.family not in RECEIPT_EVENTS:
            return "unknown"
        if self.family == "container":
            return "open"
        if not all(r.get("complete") for r in self.receipts):
            return "unknown"
        return "landed" if any(r.get("landed") for r in self.receipts) else "open"

    def lost(self) -> bool:
        """What came back cannot tell what was done: a dispatch still out or raised, or a migrated family's receipt
        that is not complete. (A craft that returned is told by its own result, but no receipt sizes what is left.)"""
        return self.running or self.raised or (self.family in RECEIPT_EVENTS and self.state() == "unknown")

    def row(self) -> dict[str, Any]:
        return {"family": self.family, "state": self.state(), "receipts": len(self.receipts),
                "dimensions": list(self.dimensions)}


@dataclass(frozen=True)
class Handback:
    """What one hand-back decides on. barrier is the newest sample version when the step came back: only a later one
    shows where the stop and protection left the Body. stopped is False while the old dispatch's stop is unanswered,
    None when its receipt said control is unknown."""
    goal: Goal | None
    scope: Any
    barrier: float | None
    stopped: bool | None
    revoked: str | None
    deadline: float | None          # monotonic: the step's own, from its first dispatch
    sample: Sample | None = None
    blocked: str | None = None      # C's reason against walking on from the sample
    counted: bool = False           # a count the step serves is read again from the bag: it needs a new sample too
    effect: Effect | None = None    # what a step that cannot be undone is known to have done


def resume_arguments(tool: str, arguments: Mapping[str, Any], receipt: Any) -> dict[str, Any]:
    """A resolved single engagement keeps its identity across a protection stop."""
    resumed = dict(arguments)
    if tool == "engage_entity" and arguments.get("sweep") is False:
        payload = receipt if isinstance(receipt, Mapping) else getattr(receipt, "result", None)
        metrics = payload.get("metrics") if isinstance(payload, Mapping) else None
        original = metrics.get("original_result") if isinstance(metrics, Mapping) else None
        if isinstance(original, Mapping):
            metrics = original.get("metrics")
        if isinstance(metrics, Mapping):
            target = metrics.get("target_uuid") or metrics.get("target_id")
            if isinstance(target, str) and target.strip():
                resumed["target"] = target
                if arguments.get("target") == "nearest_hostile":
                    from minebot.game.entity_target import NEAREST_HOSTILE_RADIUS
                    resumed["within"] = min(arguments.get("within") or NEAREST_HOSTILE_RADIUS, NEAREST_HOSTILE_RADIUS)
    return resumed


def hand_back(h: Handback, now: float) -> Decision:
    """The one decision on a stopped step handed back: revocation and loan first, then the stop, the deadline, the
    new sample, arrival, and C. none delivers nothing; deny and settle deliver a result; redispatch carries the
    seconds left of the step's own deadline."""
    if h.revoked:
        return Decision("none", reason=h.revoked)
    if h.stopped is None:
        return Decision("deny", reason="control_unknown")
    if not h.stopped:
        return Decision("pending_evidence", reason="stop_unanswered")
    left = None if h.deadline is None else round(h.deadline - now, 3)
    if left is not None and left <= 0:
        return Decision("settle", reason="deadline_exceeded")
    if h.effect is not None:
        state = h.effect.state()
        if state == "running":
            return Decision("pending_evidence", reason="effect_unreceipted")
        if state == "landed":
            return Decision("settle", reason="delivered")
        if h.sample is not None and h.sample.dimension and any(d != h.sample.dimension for d in h.effect.dimensions):
            return Decision("deny", reason="context_changed")
        if state == "unknown" and not h.counted:
            return Decision("deny", reason="effect_unknown")
    if h.goal is None and not h.counted:
        return Decision("redispatch", remaining=left)
    sample = h.sample
    if sample is not None and sample.scope != h.scope:
        return Decision("none", reason="scope_changed")
    if sample is None or (h.goal is not None and sample.cell is None) or sample.version is None or (
            h.barrier is not None and sample.version <= h.barrier):
        return Decision("pending_evidence", reason="no_sample_after_stop")
    if h.goal is None:
        return Decision("redispatch", remaining=left)
    if h.goal.reached(sample.cell):
        return Decision("settle", reason="arrived")
    if h.blocked:
        return Decision("deny", reason=h.blocked)
    return Decision("redispatch", remaining=left)


async def await_hand_back(h: Handback, *, read: Callable[[], Any], live: Callable[[], str | None],
                          stopped: Callable[[], bool | None], scope_block: Callable[[Sample], str | None],
                          count: Callable[[Mapping[str, Any]], tuple[Decision, dict[str, Any]]] | None = None,
                          effect: Callable[[], Effect | None] | None = None,
                          deliver: Callable[[Decision], str | None] | None = None,
                          trace: Any = None, **ident: Any) -> Decision:
    """Decide one hand-back, reading again until a new sample and the stop's receipt are in, at most SAMPLE_WAIT_S;
    past that the step is told position_unverified (or control_unknown), so no stack waits on a sample or a receipt
    that never comes. read returns the Body's facts now; live says why the stack may no longer get its result.
    count sizes a counted step sent again on the same facts (fill): it may settle it or deny it instead. effect reads
    what a step that cannot be undone is known to have done; one whose dispatch never ends is told effect_unknown.
    deliver names the one delivery of a result (settle or deny) to the step."""
    began = time.monotonic()
    quantity = None
    while True:
        facts = await read()
        sample = Sample.of(facts, h.scope)
        h = replace(h, revoked=live(), stopped=stopped(), sample=sample,
                    blocked=scope_block(sample) if sample is not None and h.goal is not None else None,
                    effect=effect() if effect is not None else None)
        decision = hand_back(h, time.monotonic())
        waited = time.monotonic() - began
        if decision.kind != "pending_evidence":
            break
        if waited >= SAMPLE_WAIT_S:
            unverified = "position_unverified" if h.goal is not None else "inventory_unverified"
            if decision.reason == "effect_unreceipted":
                unverified = "effect_unknown"
            decision = Decision("deny", reason=unverified if h.stopped else "control_unknown")
            break
        await asyncio.sleep(SAMPLE_POLL_S)
    if count is not None and decision.kind == "redispatch":
        sized, quantity = count(facts if isinstance(facts, Mapping) else {})
        decision = replace(sized, remaining=decision.remaining) if sized.kind == "redispatch" else sized
    delivery = deliver(decision) if deliver is not None and decision.kind in ("settle", "deny") else None
    if trace is not None:
        trace.emit(HANDBACK_EVENT, kind=decision.kind, reason=decision.reason, remaining=decision.remaining,
                   goal=list(h.goal.cell) if h.goal else None, radius=h.goal.radius if h.goal else None,
                   barrier=h.barrier, sample_version=sample.version if sample else None,
                   position=list(sample.cell) if sample and sample.cell else None, scope=h.scope,
                   sample_scope=sample.scope if sample else None, revoked=h.revoked, waited_s=round(waited, 3),
                   **({"quantity": quantity} if quantity is not None else {}),
                   **({"effect": h.effect.row()} if h.effect is not None else {}),
                   **({"delivery_id": delivery} if delivery is not None else {}), **ident)
    return decision


# -- a counted step handed back ---------------------------------------------------------------
# A step after a number of items goes on by two different accounts. A total (the count the bag must hold: a total
# tool's own count, or the measure of the item the step serves) is read again from a new inventory, whoever filled
# it. An increment (the amount the step moves itself) is credited only with the receipts its own dispatches returned
# (sid: one logical step, its dispatches the ids it was sent under), so another's fill never counts as its work and
# what it already moved is not moved again. A bag the total fills says the goal holds, not that the step succeeded.
# The container transfers' moves come back as storage_settled receipts naming their dispatch (WorkRecordStore.receipt).


@dataclass(frozen=True)
class Count:
    """One item a counted step is after. asked is the step's own count (a total tool's: the count to hold). total is
    the count the bag must hold when the step serves one. receipted: only receipts count against asked."""
    item: str
    asked: int
    total: int | None = None
    receipted: bool = False
    sign: int = 1                   # a receipt's direction: +1 into the bag, -1 out of it
    kind: str = "increment"         # total: asked is itself the count to hold (a total tool)


def _bare(item: Any) -> str:
    return str(item).removeprefix("minecraft:")


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def counts_of(tool: str, arguments: Mapping[str, Any], mode: str | None,
              measure: Mapping[str, Any] | None) -> tuple[Count, ...]:
    """The counts of a step: an increment for each item a container transfer moves or an additional tool makes, a
    total for a total tool. An item the step serves a bag measure of (not a box) has that measure as its total.
    Empty when there is nothing to size again: no total, and no receipts."""
    held = None
    if isinstance(measure, Mapping) and not measure.get("box") and _whole(measure.get("target")) and measure.get("count"):
        held = (_bare(measure["count"]), measure["target"])

    def total(item: str, into: bool = True) -> int | None:
        return held[1] if into and held is not None and held[0] == item else None

    items = arguments.get("items")
    if tool == "take_items" and isinstance(items, Mapping):
        return tuple(Count(_bare(item), n, total(_bare(item)), True) for item, n in items.items() if _whole(n) and n > 0)
    item, n = arguments.get("item"), arguments.get("count")
    if not isinstance(item, str) or not _whole(n) or n <= 0:
        return ()
    if tool == "transfer_container_item":
        into = arguments.get("direction") != "bot_to_container"
        return (Count(_bare(item), n, total(_bare(item), into), True, 1 if into else -1),)
    if mode == "total":
        return (Count(_bare(item), n, n, kind="total"),)
    gap = total(_bare(item))
    return (Count(_bare(item), n, gap),) if gap is not None else ()


def credited(counts: tuple[Count, ...], receipts: Any) -> dict[str, int | None]:
    """What a step's own receipts moved of each receipted item, in its direction; None for an item one of them left
    unverified."""
    out: dict[str, int | None] = {}
    for c in counts:
        if not c.receipted:
            continue
        got: int | None = 0
        for receipt in receipts or ():
            if _bare(receipt.get("item")) != c.item:
                continue
            into = receipt.get("direction") != "bot_to_container"
            if into != (c.sign > 0):
                continue
            if not receipt.get("complete") or not _whole(receipt.get("moved")):
                got = None
                break
            got += receipt["moved"]
        out[c.item] = got
    return out


def bag_of(facts: Mapping[str, Any]) -> dict[str, int] | None:
    """The bag's counts on a sample, item names bare; None when the sample has no whole inventory."""
    if facts.get("inventory_complete") is False:
        return None
    counts = next((facts[key] for key in ("inventory_counts", "inventory") if isinstance(facts.get(key), Mapping)),
                  None)
    if counts is None:
        return None
    bag: dict[str, int] = {}
    for name, n in counts.items():
        if isinstance(n, (int, float)) and not isinstance(n, bool):
            bag[_bare(name)] = bag.get(_bare(name), 0) + int(n)
    return bag


def fill(tool: str, arguments: Mapping[str, Any], counts: tuple[Count, ...], *,
         got: Mapping[str, int | None], have: Mapping[str, int] | None) -> tuple[Decision, dict[str, Any]]:
    """The one sizing of a counted step sent again. Per item: an increment its own receipts already moved is
    delivered; a total the bag holds is held (by whoever filled it); otherwise it is sent for the least of what its
    receipts leave of asked and what the bag lacks of its total. Every item delivered: settle delivered. Every item
    delivered or held, one held: settle goal_already_holds, which is no success of the step. A total with no whole
    bag to read is denied inventory_unverified, an increment whose receipts are unverified transfer_unverified.
    Returns the decision and the row it is traced with."""
    send: dict[str, int] = {}
    held = False
    row: dict[str, Any] = {"counts": [[c.item, c.asked, c.total, c.receipted] for c in counts],
                           "credited": dict(got), "have": {c.item: have.get(c.item, 0) for c in counts
                                                           if c.total is not None} or None if have is not None else None}
    for c in counts:
        if c.total is not None and have is None:
            return Decision("deny", reason="inventory_unverified"), {**row, "send": None}
        gap = None if c.total is None else max(0, c.total - have.get(c.item, 0))
        left = (max(0, c.asked - got[c.item]) if got.get(c.item) is not None else None) if c.receipted else (
            gap if c.kind == "total" else c.asked)
        if c.receipted and left == 0:
            continue
        if gap == 0:
            held = True
        elif left is None and gap is None:
            return Decision("deny", reason="transfer_unverified"), {**row, "send": None}
        else:
            send[c.item] = min(n for n in (left, gap) if n is not None)
    row["send"] = send
    if not send:
        return Decision("settle", reason="goal_already_holds" if held else "delivered"), row
    if tool == "take_items":
        sized = {"items": {name: send[_bare(name)] for name in arguments["items"] if _bare(name) in send}}
    elif counts[0].kind == "total":
        sized = {}
    else:
        sized = {"count": send[counts[0].item]}
    return Decision("redispatch", arguments={**arguments, **sized}), row


# -- one scheduling cycle ---------------------------------------------------------
# T is the idle frame cadence (execution_snapshot.FACT_FRAME_INTERVAL_S): from the moment an opportunity holds, the
# evidence read, the question, the fallback and the start all fit in it. START_RESERVE_S of T is kept for what runs
# from the end of Decision's wait to the start: the fallback's re-check on facts already held (no read: a fresh read
# took 50 to 420 ms) and the commit, then the start of the work. Measured over 95 committed starts, commit to start
# was 3 ms at the median, 15 ms at p95 and 169 ms at the slowest (a project's start); the re-check and the timer's
# own lateness add about 2 ms. 0.2 s covers the slowest; Decision's answers took 235 ms at the median and 352 ms at
# p95, so most still come within what is left of T.
OPPORTUNITY_EVENT = "opportunity"
START_RESERVE_S = 0.2

# The settle cause of an Agent program's wait(meanwhile='free'): a loan of the Body, not the program's end.
FREE_LOAN = "free_wait"


@dataclass
class Opportunity:
    """One ordinary opportunity of an idle Body: opened at t0, when a free Body with no E
    and no stop barrier has a feasible ordinary method, with that method prepared at once as the fallback. Asking
    again does not move t0. It closes exactly once: spent by an answer or the fallback, or withdrawn by danger, a
    revocation or an invalidation; a late answer finds it closed."""
    offer_id: str
    t0: float
    cycle_s: float
    fallback: str                   # the option key of the prepared method
    asked_at: float | None = None
    asks: int = 0
    closed: str | None = None

    def budget(self, now: float) -> float:
        """How long Decision may still be waited for: what is left of T less the commit and start reserve."""
        return self.t0 + self.cycle_s - START_RESERVE_S - now

    def ask(self, now: float) -> None:
        self.asks += 1
        if self.asked_at is None:
            self.asked_at = now

    def close(self, how: str) -> bool:
        """Spend or withdraw the opportunity; False when it was closed before."""
        if self.closed is not None:
            return False
        self.closed = how
        return True


@dataclass(frozen=True)
class LegCommit:
    """One committed leg write. An install or replace names the setting by its own commit_id and binds the
    claim it was dispatched under; a resume names that setting and the client pause it ends, and takes no
    claim. Every commit binds the policy revision and the scope digest (None with no C)."""
    commit_id: str
    op: str                         # install replace resume
    setting: str
    mode: str = "keep_moving"       # keep_moving stand
    claim_id: str | None = None
    generation: int | None = None
    pause: int | None = None
    scope: str | None = None
    policy_rev: int = POLICY_REV

    def wire(self) -> dict[str, Any]:
        """What the client is sent with setMovement or resumeLegs."""
        out: dict[str, Any] = {"commit_id": self.commit_id, "op": self.op, "setting": self.setting,
                               "scope": self.scope, "policy_rev": self.policy_rev}
        if self.pause is not None:
            out["pause"] = self.pause
        return out


LEG_COMMIT: ContextVar[LegCommit | None] = ContextVar("leg_commit", default=None)


@contextmanager
def leg_scope(leg: LegCommit | None) -> Iterator[None]:
    """The leg commit the admitted set_movement dispatch writes under."""
    token = LEG_COMMIT.set(leg)
    try:
        yield
    finally:
        LEG_COMMIT.reset(token)


class Legs:
    """The leg setting as Python committed it, and the resumes it granted. The client keeps the setting;
    the right to walk after a pause is asked for each time and granted here, never saved. An ask denied
    because the Body is held waits as the one pending ask and is decided again when the lease changes.

    Lock order: the Body's transition lock, then this one."""

    def __init__(self, trace: Any = None, control: Any = None,
                 protection: Callable[[], Any] | None = None, constraints: Any = None) -> None:
        self.trace = trace
        self.control = control
        self.protection = protection
        self.constraints = constraints
        self._lock = threading.Lock()
        self.current: LegCommit | None = None
        self.lost: str | None = None
        self._granted: set[tuple[str, Any]] = set()
        self._pending: dict[str, Any] | None = None

    def _emit(self, **fields: Any) -> None:
        if self.trace is not None:
            self.trace.emit(LEGS_EVENT, **fields)

    def _slot(self) -> tuple[str | None, str, bool]:
        """Who holds the Body now: the lease's claim (None when free), its stop state, protection running."""
        protection = bool(self.protection()) if self.protection is not None else False
        if self.control is None:
            return None, "settled", protection
        lease = self.control.snapshot()
        return (lease.claim_id if lease.holder != "none" else None), lease.stop_state, protection

    def commit(self, mode: str, claim_id: str, generation: int | None) -> LegCommit:
        """Install or replace the setting under the claim its dispatch holds."""
        with self._lock:
            commit_id = f"legs-{uuid4().hex[:12]}"
            binding = self._binding()
            leg = LegCommit(commit_id, "install" if self.current is None else "replace", commit_id, mode,
                            claim_id, generation, scope=binding.digest, policy_rev=binding.rev)
            self.current, self.lost, self._pending = leg, None, None
        self._emit(op=leg.op, decision="commit", commit_id=leg.commit_id, setting=leg.setting, mode=mode,
                   claim_id=claim_id, generation=generation, scope=leg.scope, policy_rev=leg.policy_rev)
        return leg

    def _binding(self) -> Any:
        from minebot.app.body_constraints import NO_C

        return self.constraints.binding() if self.constraints is not None else NO_C

    def lose(self, reason: str) -> LegCommit | None:
        """The client no longer holds the setting Python committed (death, disconnect, its end, a refusal).
        Returns the setting lost, if one was held."""
        with self._lock:
            gone, self.current = self.current, None
            if gone is not None:
                self.lost, self._pending = reason, None
        if gone is not None:
            self._emit(op="lose", decision="lost", setting=gone.setting, mode=gone.mode, reason=reason)
        return gone

    def ask(self, asked: Mapping[str, Any], *, via: str = "client") -> LegCommit | None:
        """The client's ask after a pause: the resume commit to send, or None and the legs stay paused."""
        setting, pause = asked.get("setting"), asked.get("pause")
        lock = self.control.transition_lock if self.control is not None else contextlib.nullcontext()
        with lock, self._lock:
            lease, stop, protection = self._slot()
            current = self.current
            binding = self._binding()
            inp = CommitInput(RESUME_ENTRY, time.time(), selected=setting, facts=(
                ("current", current.setting if current is not None else None), ("lost", self.lost),
                ("pause", pause), ("policy_rev", asked.get("policy_rev")), ("policy_rev_now", binding.rev),
                ("granted", (setting, pause) in self._granted), ("lease", lease), ("stop", stop),
                ("protection", protection), ("installer", current.claim_id if current is not None else None)))
            decision = decide(inp)
            grant = write = None
            if decision.kind == "resume" and current is not None and self.control is not None:
                # The resume is a scheduled leg write: it spends a write identity of its own, on a Body nobody
                # holds or its installer holds, no stop under way (require_commit).
                write = commit_write(self.control, RESUME_ENTRY, current.claim_id, None)
                try:
                    self.control.require_write(write, current.claim_id, None, lease_free=True)
                except CommitRefused as refused:
                    decision = Decision("deny", setting, reason=f"commit_{refused.reason}")
            if decision.kind == "resume" and current is not None:
                self._granted.add((setting, pause))
                grant = LegCommit(f"legs-{uuid4().hex[:12]}", "resume", current.setting, current.mode, pause=pause,
                                  scope=binding.digest, policy_rev=binding.rev)
            if decision.reason == "body_held":
                # One pending ask: the latest pause of the setting held now.
                self._pending = dict(asked)
            elif self._pending is not None and (self._pending.get("setting"), self._pending.get("pause")) == (
                    setting, pause):
                self._pending = None
        self._emit(op="resume", decision=decision.kind, reason=decision.reason, setting=setting, pause=pause,
                   commit_id=grant.commit_id if grant else None, write_id=write.commit_id if grant and write else None,
                   scope=binding.digest, policy_rev=asked.get("policy_rev"), policy_rev_now=binding.rev,
                   lease=lease, stop=stop, protection=protection, via=via)
        return grant

    def lease_changed(self) -> Mapping[str, Any] | None:
        """Told on every lease change (under the Body's transition lock): the pending ask to decide again, once
        the Body is free for the work that set the legs; None while it is still held."""
        with self._lock:
            pending, current = self._pending, self.current
            if pending is None or current is None:
                return None
            lease, stop, protection = self._slot()
            if protection or stop in ("stopping", "unknown") or lease not in (None, current.claim_id):
                return None
            self._pending = None
            return pending

    def answered(self, grant: LegCommit, refused: str | None) -> None:
        """What the client did with a resume commit: walked, or refused it and stays paused."""
        if self.trace is not None:
            self.trace.emit("legs_grant", commit_id=grant.commit_id, setting=grant.setting, pause=grant.pause,
                            resumed=refused is None, refused=refused)
