"""Single-owner state for the physical Body.

The object is deliberately small.  It records who may own the Body and the
native stop boundary, and holds the one preemption table (ADMISSION) that
every admission path reads.  A generation changes whenever a claim is revoked or a new claim is
admitted, so late progress/results can be recognized without guessing from a
worker's idle state.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import threading
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal

from minebot.brain.progress import ProgressAuthority

BodyHolder = Literal["none", "agent_call", "agent_plan", "unknown", "life", "threat"]
# The holders that carry the Agent's own work: its call deciding now, and its programs.
AGENT_HOLDERS = frozenset({"agent_call", "agent_plan"})
BodyStopState = Literal["running", "stopping", "settled", "unknown"]
# Who holds the Body, by the four executors of the state table:
# the Agent's call deciding
# now, a protective episode, the Agent's own queued or delegated work, and
# the Body's own standing defaults and life actions.
BodyRole = Literal["agent_now", "protection", "agent_work", "body_work"]
Admission = Literal["take", "take_if_able", "wait", "queue"]

_ROLE_OF_HOLDER: dict[str, BodyRole] = {
    "agent_call": "agent_now",
    "agent_plan": "agent_work",
    "life": "body_work",
    "threat": "protection",
}

# The one preemption table: the newcomer
# by row, the role holding the Body by column. "take": the holder is stopped
# (a plan or item is paused and can go on); "take_if_able": the holder is
# stopped only when the newcomer's action can be carried out now
# (reflex_question.cannot_carry_out, and not a call that already failed the
# same way where the Body stands: body_loop.SAME_FAILURE_YIELDS), else the
# holder goes on and the Agent hears why; "wait": the newcomer waits for the
# holder to end; "queue": it runs after the holder, in the Agent's order.
# Instincts act inside the Body and claim nothing. A direct call can take over
# observed tactics through protection_yields. Queued work waits for handover.
# Protection meets the Agent's running call inside that call's own
# supervision (idle frames are not asked while a call runs); a newer
# protective episode replaces the older one (two chains alive at once refused
# each other's steps).
ADMISSION: dict[BodyRole, dict[BodyRole, Admission]] = {
    "agent_now": {"agent_now": "take", "protection": "wait", "agent_work": "take", "body_work": "take"},
    "protection": {"agent_now": "take_if_able", "protection": "take_if_able",
                   "agent_work": "take_if_able", "body_work": "take_if_able"},
    "agent_work": {"agent_now": "wait", "protection": "wait", "agent_work": "queue", "body_work": "take"},
    "body_work": {"agent_now": "wait", "protection": "wait", "agent_work": "wait", "body_work": "wait"},
}

# A call waiting for running protection looks this often whether protection
# can still carry out its running action.
PROTECTION_TURN_POLL_S = 0.25


def role_of(holder: str | None, role: str | None = None) -> BodyRole | None:
    """The executor role of a claim: the one it was given, else its holder's."""
    if role in ADMISSION:
        return role  # type: ignore[return-value]
    return _ROLE_OF_HOLDER.get(str(holder or ""))


def admission(newcomer: str, held: str | None) -> Admission:
    """What the table says when the newcomer role asks for a Body the held role holds.

    A free Body (held None) admits anyone: "take" with nothing to stop.
    """
    row = ADMISSION.get(newcomer)  # type: ignore[arg-type]
    if row is None:
        raise ValueError(f"unknown Body role: {newcomer!r}")
    if held is None:
        return "take"
    return row[held]  # type: ignore[index]


async def await_admission(
    newcomer: BodyRole, claim_id: str | None, control: "BodyControl", *,
    running_protection: Callable[[], Any] | None = None,
    protection_yields: Callable[[str | None], Awaitable[bool]] | None = None,
    waiting: str | None = None,
    on_wait: Callable[[BodyRole | None, Any], None] | None = None,
    on_admit: Callable[[BodyRole | None, float], None] | None = None,
) -> BodyRole | None:
    """Every newcomer to the Body asks here, and waits here as long as the table says "wait" or "queue".

    The held role is protection while a protective action executes (running_protection, not the
    caller's own task), else the role of the claim holding the Body, None when the Body is free or
    held under the newcomer's own claim. Returns the held role once the newcomer may take the Body:
    "take", or "take_if_able" (protection; whether it is able was judged where the Body facts are,
    body_loop._cannot_take). The Agent's call waiting for protection takes it once protection's
    episode yields (protection_yields). The caller stops what it took
    the Body from. A newcomer that waited is told once it is admitted (on_admit), with the role it
    takes the Body from and how long it waited.
    """
    told, began = False, time.monotonic()

    def admitted(held: BodyRole | None) -> BodyRole | None:
        if told and on_admit is not None:
            on_admit(held, time.monotonic() - began)
        return held

    while True:
        running = running_protection() if newcomer != "protection" and running_protection else None
        if running is not None and asyncio.current_task() in running[0]:
            running = None  # a step of the protective transaction itself
        snapshot = control.snapshot()
        if running is not None:
            held: BodyRole | None = "protection"
        elif snapshot.holder in {"none", "unknown"} or (claim_id is not None and snapshot.claim_id == claim_id):
            held = None
        else:
            held = snapshot.role or role_of(snapshot.holder)
        if admission(newcomer, held) in ("take", "take_if_able"):
            return admitted(held)
        if (held == "protection" and newcomer == "agent_now" and protection_yields is not None
                and await protection_yields(waiting)):
            return admitted(held)
        if not told and on_wait is not None:
            told = True
            on_wait(held, running)
        if running is not None and running[0]:
            # Woken the moment protection's action stops, not when its transaction ends.
            await asyncio.wait(running[0], timeout=PROTECTION_TURN_POLL_S, return_when=asyncio.FIRST_COMPLETED)
        else:
            await asyncio.sleep(PROTECTION_TURN_POLL_S)


@dataclass(frozen=True)
class BodyControlSnapshot:
    holder: BodyHolder
    claim_id: str | None
    generation: int
    stop_state: BodyStopState
    since: float
    role: BodyRole | None = None
    commit_id: str | None = None    # the claim identity the holder took the Body on

    @property
    def live(self) -> bool:
        """Someone holds the Body and its work is running."""
        return self.holder not in {"none", "unknown"} and self.stop_state == "running"

    def to_payload(self) -> dict[str, object]:
        return {
            "holder": self.holder,
            "role": self.role,
            "claim_id": self.claim_id,
            "generation": self.generation,
            "stop_state": self.stop_state,
            "since_monotonic": self.since,
        }


CommitOp = Literal["claim", "write", "stop"]
# How many issued, unspent identities and spent ids the ledger keeps; an older one reads as unknown.
COMMIT_MEMORY = 4096


@dataclass(frozen=True)
class Commit:
    """One identity the commit point (commit_next) issued for one operation on the Body. A claim names the
    claim it takes and the generation it found (the slot as committed); a write names the claim, the generation
    it writes under and its own dispatch; a stop names the claim, generation and dispatch it stops."""
    commit_id: str
    op: CommitOp
    entry: str
    claim_id: str | None
    generation: int | None
    holder: str | None = None
    role: str | None = None
    dispatch_id: str | None = None
    stop_id: str | None = None
    scope: str | None = None        # the digest of C the operation was committed under (body_constraints)
    policy_rev: int = 0

    def keys(self) -> dict[str, object]:
        return {"commit_id": self.commit_id, "op": self.op, "entry": self.entry, "claim_id": self.claim_id,
                "generation": self.generation, "dispatch_id": self.dispatch_id, "stop_id": self.stop_id}


class CommitRefused(RuntimeError):
    """A claim, write or stop without a current identity of its own: missing, replayed, stale or not issued."""

    def __init__(self, op: str, reason: str) -> None:
        super().__init__(f"commit_refused:{op}:{reason}")
        self.op = op
        self.reason = reason


class CommitLedger:
    """The identities the commit point issued and which of them were spent. require_commit spends one
    for exactly one operation; a refusal spends nothing and is told to the listener."""

    def __init__(self, lock: Any) -> None:
        self._lock = lock
        self._open: OrderedDict[str, Commit] = OrderedDict()
        self._spent: OrderedDict[str, str] = OrderedDict()
        self.listener: Callable[[dict[str, object]], None] | None = None
        self.refusals: list[dict[str, object]] = []

    def issue(self, commit: Commit) -> Commit:
        """Only commit_next issues: the identity becomes spendable once."""
        with self._lock:
            self._open[commit.commit_id] = commit
            while len(self._open) > COMMIT_MEMORY:
                self._open.popitem(last=False)
        return commit

    def check(self, op: str, commit: Commit | None, actual: dict[str, object]) -> str | None:
        """Why this identity cannot be spent for op on these facts, or None."""
        if commit is None:
            return "missing"
        if commit.commit_id in self._spent:
            return "replayed"
        if self._open.get(commit.commit_id) != commit:
            return "not_issued"
        if commit.op != op:
            return "wrong_op"
        for key, value in actual.items():
            if getattr(commit, key) != value:
                return "stale" if key == "generation" else f"mismatch_{key}"
        return None

    def spend(self, commit: Commit) -> None:
        self._open.pop(commit.commit_id, None)
        self._spent[commit.commit_id] = commit.op
        while len(self._spent) > COMMIT_MEMORY:
            self._spent.popitem(last=False)

    def refuse(self, op: str, commit: Commit | None, reason: str, **actual: object) -> CommitRefused:
        keys = commit.keys() if commit is not None else {"commit_id": None, "op": None}
        row = {**keys, "commit_op": keys.pop("op"), "op": op, "reason": reason, "actual": dict(actual)}
        self.refusals.append(row)
        del self.refusals[:-64]
        listener = self.listener
        if listener is not None:
            try:
                listener(row)
            except Exception:
                pass
        return CommitRefused(op, reason)


# Generation invalidations that end the standing work of every owner: the
# world, the goal or the session changed. Any other invalidation (a tool
# timing out, a call handed over) touches only the claim it names.
LIFECYCLE_INVALIDATION_TOKENS = (
    "death", "disconnect", "goal_", "runtime_closed", "session_close",
    "user_", "reset", "body_recovery", "cancel_all",
)

# (operation, before, after, cause): told after every change of holder,
# claim or stop state, inside the lock, so listeners see them in order.
ControlListener = Callable[[str, "BodyControlSnapshot", "BodyControlSnapshot", "str | None"], None]


class BodyControl:
    """Thread-safe single Body claim and native settlement record."""

    def __init__(self, authority: ProgressAuthority | None = None) -> None:
        self._lock = threading.RLock()
        self.commits = CommitLedger(self._lock)
        # The directed stops under way, by stop id: until each has its receipt no new claim writes.
        self._stops: dict[str, Commit] = {}
        self._stop_unknown = False
        self.authority = authority or ProgressAuthority()
        self._holder: BodyHolder = "none"
        self._role: BodyRole | None = None
        self._claim_id: str | None = None
        self._commit_id: str | None = None
        self._generation = self.authority.current_generation()
        self.last_stop: dict[str, object] = {}
        self._stop_state: BodyStopState = "settled"
        self._since = time.monotonic()
        self.listener: ControlListener | None = None
        self.authority.add_generation_listener(self._on_generation_invalidated)

    @property
    def transition_lock(self):
        """Share the claim boundary with its projections, without a second lock order."""
        return self._lock

    def _told(self, operation: str, before: BodyControlSnapshot, cause: str | None = None) -> None:
        listener = self.listener
        if listener is None:
            return
        after = self.snapshot()
        if (before.holder, before.claim_id, before.stop_state) == (after.holder, after.claim_id, after.stop_state):
            return
        try:
            listener(operation, before, after, cause)
        except Exception:
            pass  # a record of control never stands in its way

    def _on_generation_invalidated(self, reason: str, generation: int) -> None:
        """Mirror external authority invalidation into the physical owner.

        Generation invalidation can happen outside the normal cancellation
        method (goal replacement, transport recovery, or a body recovery
        path).  Leaving the old holder in ``running`` would make ``owns``
        false while still rejecting every new claim.  Mark it explicitly
        unknown so only native confirmation can clear the quarantine.
        """
        with self._lock:
            before = self.snapshot()
            self._generation = generation
            if self._holder not in {"none", "unknown"}:
                self._holder = "unknown"
                self._stop_state = "unknown"
                self.last_stop = {
                    "native_stopped": False,
                    "reason": reason,
                    "generation": generation,
                    "at_monotonic": time.monotonic(),
                }
                self._since = time.monotonic()
            self._told("invalidated", before, reason)

    def snapshot(self) -> BodyControlSnapshot:
        with self._lock:
            return BodyControlSnapshot(
                holder=self._holder,
                claim_id=self._claim_id,
                generation=self._generation,
                stop_state=self._stop_state,
                since=self._since,
                role=self._role if self._holder not in {"none", "unknown"} else None,
                commit_id=self._commit_id if self._holder not in {"none", "unknown"} else None,
            )

    @property
    def unknown(self) -> bool:
        return self.snapshot().stop_state == "unknown"

    @property
    def unsettled(self) -> bool:
        """A claim is refused now: control is unknown or a stop is under way."""
        return self.snapshot().stop_state in {"unknown", "stopping"}

    @property
    def pending_stops(self) -> tuple[str, ...]:
        """The stop ids of the directed stops still waiting for their receipt."""
        with self._lock:
            return tuple(self._stops)

    def stops_under_way(self) -> dict[str, Commit]:
        """The directed stops still waiting for their receipt, by stop id."""
        with self._lock:
            return dict(self._stops)

    def claim(self, claim_id: str, *, holder: BodyHolder = "agent_call",
              role: BodyRole | None = None, commit: Commit | None = None) -> BodyControlSnapshot:
        """Take the Body on the claim identity the commit point issued for exactly this claim, holder, role
        and the generation it found (require_commit). A missing, replayed or stale identity is refused."""
        if not claim_id:
            raise ValueError("Body claim_id must be non-empty")
        with self._lock:
            actual = dict(claim_id=claim_id, holder=holder, role=role, generation=self._generation)
            reason = self.commits.check("claim", commit, actual)
            if reason is not None:
                raise self.commits.refuse("claim", commit, reason, **actual)
            if self._stop_state in {"unknown", "stopping"}:
                raise RuntimeError("body_control_unknown")
            if self._holder not in {"none", "unknown"} and self._claim_id != claim_id:
                raise RuntimeError(f"body_busy:{self._claim_id or self._holder}")
            assert commit is not None
            self.commits.spend(commit)
            before = self.snapshot()
            same_owner = self._claim_id == claim_id and self._holder not in {"none", "unknown"}
            if self._claim_id != claim_id or self._holder == "none":
                self._generation = self.authority.next_generation()
            # The owner's next step claims again without naming its role: an
            # Agent's call item stays agent_now through its plan steps.
            self._role = self._role if same_owner and role is None else role_of(holder, role)
            self._holder = holder
            self._claim_id = claim_id
            self._commit_id = commit.commit_id
            self._stop_state = "running"
            self._since = time.monotonic()
            self._told("claim", before)
            return self.snapshot()

    def require_write(self, commit: Commit | None, claim_id: str | None, generation: int | None, *,
                      lease_free: bool = False) -> Commit:
        """A scheduled physical write spends its own write identity: issued for this claim and generation,
        the claim still owning the Body at that generation. A write that takes no lease (the legs' resume)
        goes only on a Body nobody holds or its installer holds, with no stop under way."""
        with self._lock:
            actual = dict(claim_id=claim_id, generation=generation)
            reason = self.commits.check("write", commit, actual)
            if reason is None:
                if lease_free:
                    free = self._holder == "none" and self._stop_state == "settled" and not self._stops
                    able = free or (claim_id is not None and self.owns(claim_id))
                else:
                    able = claim_id is not None and self.owns(claim_id, generation)
                if not able:
                    reason = "stopping" if self._stop_state in {"stopping", "unknown"} or self._stops else "not_owner"
            if reason is not None:
                raise self.commits.refuse("write", commit, reason, **actual)
            assert commit is not None
            self.commits.spend(commit)
            return commit

    def mark_stopping(self, claim_id: str | None = None, *, reason: str | None = None,
                      commit: Commit | None = None) -> BodyControlSnapshot:
        """A directed stop starts on its own stop identity, bound to the claim, generation and dispatch it
        stops. From here no new claim writes until that stop's receipt (stop_receipt)."""
        with self._lock:
            if claim_id is not None and self._claim_id not in {None, claim_id}:
                return self.snapshot()
            actual = dict(claim_id=self._claim_id, generation=self._generation)
            why = self.commits.check("stop", commit, actual)
            if why is not None:
                raise self.commits.refuse("stop", commit, why, **actual)
            assert commit is not None and commit.stop_id
            self.commits.spend(commit)
            self._stops[commit.stop_id] = commit
            before = self.snapshot()
            self._stop_state = "stopping"
            # Releasing the claim invalidates callbacks from the old owner.
            self._generation = self.authority.next_generation()
            self._since = time.monotonic()
            self._told("stopping", before, reason)
            return self.snapshot()

    def stop_receipt(self, stop_id: str | None, native_stopped: bool, *,
                     life_ended: bool = False) -> BodyControlSnapshot:
        """The receipt of one directed stop. Only a receipt naming a stop under way counts; any other is
        refused and the writes stay quarantined. When the last stop under way has its receipt the Body
        settles, or turns unknown when a receipt did not confirm the native stop.

        A death's own stop (life_ended) answers for every stop under way: death ends every dispatch of the
        old life, so no stop of that life waits on another's receipt, and the native reset it confirmed
        stands for them all."""
        with self._lock:
            stop = self._stops.pop(stop_id, None) if stop_id else None
            if stop is None:
                self.commits.refuse("stop", None, "receipt_unmatched", stop_id=stop_id, pending=tuple(self._stops))
                return self.snapshot()
            if life_ended:
                self._stops.clear()
                self._stop_unknown = not native_stopped
            else:
                self._stop_unknown = self._stop_unknown or not native_stopped
            if self._stops:
                return self.snapshot()
            unknown, self._stop_unknown = self._stop_unknown, False
            if unknown:
                return self.mark_unknown(claim_id=stop.claim_id)
            self.last_stop = {
                "native_stopped": True,
                "stop_id": stop.stop_id,
                "generation": self._generation,
                "at_monotonic": time.monotonic(),
            }
            return self.settle(claim_id=stop.claim_id)

    def settle(self, *, claim_id: str | None = None, generation: int | None = None,
               cause: str | None = None) -> BodyControlSnapshot:
        """Give the Body back. A run releases only its own claim (and generation, when it names one). While
        a directed stop is under way the claim is released but the stop barrier stays until its receipt. cause
        says why to whoever listens (a free wait lends the Body)."""
        with self._lock:
            if claim_id is not None and self._claim_id not in {None, claim_id}:
                return self.snapshot()
            if generation is not None and self._generation != generation:
                return self.snapshot()
            before = self.snapshot()
            self._holder = "none"
            self._claim_id = None
            self._since = time.monotonic()
            if self._stops:
                self._stop_state = "stopping"
                self._told("release", before)
                return self.snapshot()
            self._stop_state = "settled"
            self._generation = self.authority.current_generation()
            self._told("settle", before, cause)
            return self.snapshot()

    def mark_unknown(self, *, claim_id: str | None = None) -> BodyControlSnapshot:
        with self._lock:
            if claim_id is not None and self._claim_id not in {None, claim_id}:
                return self.snapshot()
            before = self.snapshot()
            self._holder = "unknown"
            self._stop_state = "unknown"
            self.last_stop = {
                "native_stopped": False,
                "reason": "confirmation_missing",
                "generation": self._generation,
                "at_monotonic": time.monotonic(),
            }
            self._since = time.monotonic()
            self._told("unknown", before, "confirmation_missing")
            return self.snapshot()

    def confirm_native_stopped(self, native_stopped: bool) -> BodyControlSnapshot:
        """A native probe's answer on an unknown Body. It does not stand in for a directed stop's receipt:
        with a stop under way the Body stays as it is."""
        if native_stopped:
            with self._lock:
                if self._stops:
                    return self.snapshot()
                self.last_stop = {
                    "native_stopped": True,
                    "generation": self._generation,
                    "at_monotonic": time.monotonic(),
                }
                return self.settle()
        return self.mark_unknown()

    def owns(self, claim_id: str, generation: int | None = None) -> bool:
        with self._lock:
            return (
                self._claim_id == claim_id
                and self._holder not in {"none", "unknown"}
                and self._stop_state == "running"
                and self.authority.generation_current(self._generation)
                and (generation is None or self._generation == generation)
            )


__all__ = ["ADMISSION", "Admission", "BodyControl", "Commit", "CommitLedger", "CommitRefused", "BodyControlSnapshot", "BodyHolder", "BodyRole",
           "BodyStopState", "ControlListener", "LIFECYCLE_INVALIDATION_TOKENS", "admission", "await_admission",
           "role_of"]
