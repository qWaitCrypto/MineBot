"""The fixed soft scope C: one versioned set of boxes the
Agent installs, and the one binding (scope, policy_rev) that method filtering, the commit re-check, the leg
resume and the run monitor all read.

C is a set of world-coordinate foot-cell AABBs in one fixed dimension, closed (integer endpoints inclusive);
a position's foot cell is the floor of each coordinate. Several boxes mean their intersection R. A box is
released by its until (a three-valued fact expression: unknown is sampled again) or by its hard deadline on
the monotonic clock; {"next_edge": "day"} releases it only on entering day. Every change and every release
moves policy_rev. No C (no boxes) leaves every path as it was.

C applies to all ordinary work (Agent programs, queued programs as they run, the Body's own work and
defaults); instincts and a real protection episode E are exempt. A restriction is not an action failure:
it is a block with one of three reasons and any partial effect, keyed by (item_rev, method/step, the
relevant constraint digest, the deciding facts). The need stays open and no failure count moves.

The monitor watches transitions, not the state of being outside: on adjacent samples of one ordinary
motion, 0 -> d>0 or 0 < d_now < d_next stops that motion once; standing at the edge, moving inward and
moving sideways do not. A motion with no sample for longer than the watch window is closed out apart.

A dedicated return is judged by its route instead while it walks one the client
bound: a version ends in R, a replan is no longer than the length L left, and each completed segment leaves L
strictly shorter, so d may rise on the way round an obstacle. Before a route is bound it is ordinary motion,
and after its first d = 0 sample the box rules apply again. It succeeds only on a fresh d = 0 sample; a
return that ends otherwise is a block, recorded once per (C, cell, cause).
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import hashlib
import ast
import json
import math
import threading
import time
from typing import Any, Callable, Iterator, Mapping

from minebot.app import guards
from minebot.body.interaction_support import INTERACTION_RANGE
from minebot.game.real_client_ipc import SCOPE_EXEMPT

EVENT = "scope"
BLOCK_EVENT = "scope_block"
MONITOR_EVENT = "scope_monitor"
ROUTE_EVENT = "scope_route"
# The dedicated return's tool, and the unit its route length is in (|dx|+|dy|+|dz| per movement).
RETURN = "return_into"
ROUTE_UNIT = "cell_edges"
OUTSIDE = "outside_constraint"      # the call conflicts with C
UNVERIFIED = "scope_unverified"     # evidence or capability is missing to show it keeps C
CHANGED = "scope_changed"           # withdrawn in flight, or the monitor stopped it
REASONS = frozenset({OUTSIDE, UNVERIFIED, CHANGED})
# M: the longest a watched ordinary motion may go without a position sample before it is closed out apart. The
# client's monitor samples every tick; Python samples the client's state snapshot, about every 20 ticks (1 s), so M
# is two snapshots: one late snapshot does not close a motion, a client that stopped reporting does.
WATCH_S = 2.0
DIMENSIONS = {"overworld": "minecraft:overworld", "nether": "minecraft:the_nether", "end": "minecraft:the_end",
              "the_nether": "minecraft:the_nether", "the_end": "minecraft:the_end"}


def dimension_id(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if not text:
        return None
    return text if ":" in text else DIMENSIONS.get(text)


def foot_cell(position: Any) -> tuple[int, int, int] | None:
    """The foot cell of a position: the floor of each coordinate, None when it is not a position."""
    if isinstance(position, Mapping):
        position = [position.get(axis) for axis in ("x", "y", "z")]
    if not isinstance(position, (list, tuple)) or len(position) != 3:
        return None
    try:
        values = [float(value) for value in position]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in values):
        return None
    return tuple(math.floor(value) for value in values)  # type: ignore[return-value]


@dataclass(frozen=True)
class Box:
    dimension: str
    lo: tuple[int, int, int]
    hi: tuple[int, int, int]

    def d(self, cell: tuple[int, int, int]) -> int:
        """Distance from a point to the region: the sum over axes of how far the cell lies outside."""
        return sum(max(lo - p, 0, p - hi) for lo, p, hi in zip(self.lo, cell, self.hi))

    def contains(self, cell: tuple[int, int, int]) -> bool:
        return self.d(cell) == 0

    def intersect(self, other: "Box") -> "Box | None":
        if other.dimension != self.dimension:
            return None
        lo = tuple(max(a, b) for a, b in zip(self.lo, other.lo))
        hi = tuple(min(a, b) for a, b in zip(self.hi, other.hi))
        return None if any(a > b for a, b in zip(lo, hi)) else Box(self.dimension, lo, hi)  # type: ignore[arg-type]

    def covers(self, other: "Box") -> bool:
        return (self.dimension == other.dimension and all(a <= b for a, b in zip(self.lo, other.lo))
                and all(a >= b for a, b in zip(self.hi, other.hi)))

    def nearest(self, cell: tuple[int, int, int]) -> tuple[int, int, int]:
        return tuple(min(max(p, lo), hi) for lo, p, hi in zip(self.lo, cell, self.hi))  # type: ignore[return-value]

    def reach(self, block: tuple[int, int, int]) -> float:
        """From the nearest eye of a foot cell in the box to the centre of the block."""
        eye = [min(max(b + 0.5, lo + 0.5), hi + 0.5) for lo, b, hi in zip(self.lo, block, self.hi)]
        eye[1] = min(max(block[1] + 0.5, self.lo[1] + 1.62), self.hi[1] + 1.62)
        return math.dist(eye, [b + 0.5 for b in block])

    def payload(self) -> dict[str, Any]:
        return {"dimension": self.dimension, "lo": list(self.lo), "hi": list(self.hi)}


@dataclass(frozen=True)
class Constraint:
    cid: str
    box: Box
    timeout_s: float
    deadline: float                         # on the monotonic clock
    until: Any = None                       # a guards where-expression, or {"next_edge": "day"}
    added_rev: int = 0
    applies_to: str = "all_normal"
    strength: str = "soft"
    day_seen: str | None = None             # next_edge: the phase last sampled

    def payload(self, now: float | None = None) -> dict[str, Any]:
        out = {"id": self.cid, **self.box.payload(), "until": self.until, "timeout_s": self.timeout_s,
               "applies_to": self.applies_to, "strength": self.strength, "rev": self.added_rev}
        if now is not None:
            out["left_s"] = round(max(0.0, self.deadline - now), 3)
        return out


@dataclass(frozen=True)
class Binding:
    """The one (scope, policy_rev) every reader of C shares. status is none (no C), pending (accepted, the
    backend has not confirmed it watches this revision) or active."""
    rev: int = 0
    constraints: tuple[Constraint, ...] = ()
    status: str = "none"
    gap: str | None = None                  # the capability missing while pending

    @property
    def region(self) -> Box | None:
        boxes = [row.box for row in self.constraints]
        if not boxes:
            return None
        region: Box | None = boxes[0]
        for box in boxes[1:]:
            region = region.intersect(box) if region is not None else None
        return region

    @property
    def digest(self) -> str | None:
        if not self.constraints:
            return None
        text = json.dumps([[row.cid, row.box.payload()] for row in sorted(self.constraints, key=lambda r: r.cid)],
                          sort_keys=True)
        return hashlib.sha1(text.encode()).hexdigest()[:12]

    def payload(self, now: float | None = None) -> dict[str, Any]:
        region = self.region
        return {"policy_rev": self.rev, "status": self.status, "digest": self.digest,
                "region": region.payload() if region is not None else None,
                "constraints": [row.payload(now) for row in self.constraints], "capability_gap": self.gap,
                "watch_s": WATCH_S}


NO_C = Binding()


def binding_of(payload: Any) -> Binding:
    """The binding a frame carries (Binding.payload) as one region at its revision."""
    region = payload.get("region") if isinstance(payload, Mapping) else None
    if not isinstance(region, Mapping):
        return NO_C
    box = Box(str(region["dimension"]), tuple(region["lo"]), tuple(region["hi"]))  # type: ignore[arg-type]
    return Binding(int(payload.get("policy_rev") or 0), (Constraint("region", box, math.inf, math.inf),),
                   str(payload.get("status") or "pending"), payload.get("capability_gap"))


class Rejected(ValueError):
    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _cell(value: Any, name: str) -> tuple[int, int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise Rejected("invalid", f"{name} is [x, y, z]")
    out = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or float(item) != math.floor(float(item)):
            raise Rejected("invalid", f"{name} has integer cell coordinates")
        out.append(int(item))
    return tuple(out)  # type: ignore[return-value]


def _until(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, Mapping) and set(value) == {"next_edge"}:
        if value["next_edge"] != "day":
            raise Rejected("invalid", "next_edge is day")
        return {"next_edge": "day"}
    if not isinstance(value, Mapping) or not value:
        raise Rejected("invalid", "until is a fact expression or {\"next_edge\": \"day\"}")
    return dict(value)


@dataclass(frozen=True)
class Verdict:
    """What C says about one ordinary call: allowed (maybe with its arrival narrowed), or blocked."""
    ok: bool
    reason: str | None = None
    arguments: Mapping[str, Any] | None = None   # the call as narrowed, when it was
    detail: Mapping[str, Any] = field(default_factory=dict)


ALLOW = Verdict(True)
# Each protection or instinct command tells the client that the ordinary work scope is suspended.
EXEMPT = SCOPE_EXEMPT


@contextmanager
def exempt(on: bool = True) -> Iterator[None]:
    token = EXEMPT.set(bool(on))
    try:
        yield
    finally:
        EXEMPT.reset(token)


def leaving_harm(facts: Any, tool: str = "", arguments: Mapping[str, Any] | None = None) -> str | None:
    """Why C does not hold back a movement now: the Body is being harmed (reflex_question.harm_now: "harm_now"), or
    its exposure says harm is due (exposure.urgent against a frame that saw no threat: a strike under way, or a hit
    that takes all the health it has: "harm_due"); None otherwise. A move made then leaves the harm, whatever tool
    makes it, so C, the Agent's own fence, neither refuses nor stops it, as it does not bind protection; the result
    says the scope was left and why."""
    from minebot.app import reflex_question as rq
    from minebot.contract import exposure

    if not isinstance(facts, Mapping) or not facts:
        return None
    if rq.harm_now(facts):
        return "harm_now"
    # The head can be out for a breath as an exit starts. A lite sample can
    # also omit the eye fluid entirely. Only an air rescue uses this evidence.
    if rq.air_rescue(tool, arguments or {}) and (rq.needs_air(facts) or rq.low_air(facts)):
        return "low_air"
    mobs = {str(mob.get("id") or f"{mob.get('name')}@{index}"):
            frozenset(sign for sign in exposure.STRIKE_SIGNS if mob.get(sign) is True)
            for index, mob in enumerate(rq.hostiles(facts))}
    if exposure.urgent(exposure.Watch({}, {}), exposure.watch(facts, mobs)):
        return "harm_due"
    return None


# Motions bound by their own arguments rather than a target cell by stand point and radius.
# A shaft keeps the Body's column: +1 up, -1 down. A nearby placement or pickup, or a furnace clear given no pos (it
# finds its furnaces within search_radius), stays within its radius of the Body.
SHAFTS = {"dig_down": -1, "dig_up": 1}
NEARBY = frozenset({"place_here", "pickup_items", "clear_furnace"})
# Work that keeps to the cells of a box when given one: under C each call is sent with R as its "within", and only
# the cells inside R are worked. A gathering with no bound target is admitted so, since it then has one: R itself.
BOXED = frozenset({"collect_resource", "mine_block_collect"})


def shaft_end(tool: str, arguments: Mapping[str, Any], cell: tuple[int, int, int]) -> tuple[int, int, int] | None:
    """The cell a shaft call ends in: its target_y (or {"below_body": n}), cut short by max_steps."""
    way, target, steps = SHAFTS[tool], arguments.get("target_y"), arguments.get("max_steps")
    if isinstance(target, Mapping) and isinstance(target.get("below_body"), int):
        target = cell[1] - target["below_body"]
    if not isinstance(target, int) or isinstance(target, bool):
        return None
    if isinstance(steps, int) and not isinstance(steps, bool) and steps > 0:
        target = max(target, cell[1] - steps) if way < 0 else min(target, cell[1] + steps)
    return (cell[0], target, cell[2])


def target_of(arguments: Mapping[str, Any]) -> tuple[int, int, int] | None:
    """The cell a call is bound to: its target, the place a named creature was seen (near), or the anchor, origin or
    start cell of the work it lays out."""
    for key in ("pos", "position", "target", "near", "block", "at", "farmland_pos", "anchor", "origin", "start"):
        cell = foot_cell(arguments.get(key)) if key in arguments else None
        if cell is not None:
            return cell
    if all(axis in arguments for axis in ("x", "y", "z")):
        return foot_cell([arguments["x"], arguments["y"], arguments["z"]])
    return None


def moves(tool: str, arguments: Mapping[str, Any], position: Any) -> bool:
    """Whether this call takes the Body away from where it stands, by the tool's one declared mobility
    (registry.MOBILITY): an approach moves only when its bound target is out of interaction reach of the Body's
    foot cell (or either is unknown); a lasting setting moves only when it sets the legs going."""
    from minebot.brain.registry import mobility_of

    if tool == "set_movement":
        return arguments.get("mode") == "keep_moving"
    if tool == "engage_entity" and arguments.get("hold_position") is True:
        return False
    mobility = mobility_of(tool)
    if mobility != "approach":
        return mobility == "moving"
    cell, target = foot_cell(position), target_of(arguments)
    return cell is None or target is None or Box("", cell, cell).reach(target) > INTERACTION_RANGE


def program_moves(code: str | ast.Module, position: Any) -> bool:
    """Whether a program may take the Body away: any call of a Body tool in it that moves (moves), its arguments
    read where they are written as literals. A program that cannot be read is taken to move."""
    from minebot.brain.registry import MOBILITY

    try:
        tree = code if isinstance(code, ast.Module) else ast.parse(code)
    except (SyntaxError, ValueError):
        return True
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in MOBILITY):
            continue
        arguments: dict[str, Any] = {}
        for keyword in node.keywords:
            try:
                arguments[str(keyword.arg)] = ast.literal_eval(keyword.value)
            except (ValueError, TypeError, SyntaxError):
                continue
        if moves(node.func.id, arguments, position):
            return True
    return False


def judge(binding: Binding, *, tool: str, arguments: Mapping[str, Any], moves: bool,
          position: Any, dimension: Any) -> Verdict:
    """judge_call, and a work call of BOXED that C admits is sent with R as its "within"."""
    verdict = judge_call(binding, tool=tool, arguments=arguments, moves=moves, position=position, dimension=dimension)
    if not verdict.ok or tool not in BOXED or binding.region is None or not binding.constraints:
        return verdict
    sent = verdict.arguments if verdict.arguments is not None else arguments
    return Verdict(True, arguments={**sent, "within": binding.region.payload()}, detail=verdict.detail)


def judge_call(binding: Binding, *, tool: str, arguments: Mapping[str, Any], moves: bool,
               position: Any, dimension: Any) -> Verdict:
    """Check the active scope on one ordinary call, before it is sent. No C allows everything; a call that does not
    move runs where it stands. A move needs C watched (active), a known position in C's dimension and a bound
    target: its arrival set (GoalNear) is narrowed to the cells of R in it, never moved to pretend success,
    and a target it only works on must be touchable from R. Exploring, following and other unbound motion
    is not run."""
    region = binding.region
    if not binding.constraints or region is None or not moves:
        return ALLOW
    detail: dict[str, Any] = {"policy_rev": binding.rev, "digest": binding.digest,
                              "constraint_ids": [row.cid for row in binding.constraints]}
    cell = foot_cell(position)
    detail["position"] = list(cell) if cell is not None else None
    if cell is None:
        return Verdict(False, UNVERIFIED, detail={**detail, "why": "position_unknown"})
    if dimension_id(dimension) != region.dimension:
        return Verdict(False, OUTSIDE, detail={**detail, "why": "other_dimension", "dimension": dimension_id(dimension)})
    detail["d"] = region.d(cell)
    if binding.status != "active":
        return Verdict(False, UNVERIFIED, detail={**detail, "why": binding.gap or "monitor_unconfirmed"})
    if tool == RETURN:
        # The return serves this revision of C; the client binds its route and judges it by length.
        return Verdict(True, arguments={**arguments, "policy_rev": binding.rev}, detail=detail)
    if tool == "set_movement":
        # keep_moving: the client picks the legs' points inside R and watches them (its leg check).
        return Verdict(True, detail=detail)
    end = shaft_end(tool, arguments, cell) if tool in SHAFTS else None
    if end is not None:
        # A straight column: every cell of it is in R when its end is and the Body is, and from outside d only
        # falls along it when its end is in R.
        detail["target"] = list(end)
        return Verdict(True, detail=detail) if region.contains(end) else Verdict(
            False, OUTSIDE, detail={**detail, "why": "arrival_outside"})
    target = target_of(arguments)
    if target is None and (tool in BOXED or tool in NEARBY and detail["d"] == 0):
        # Within its radius of a Body in R; the monitor stops any step out.
        return Verdict(True, detail=detail)
    if target is None:
        return Verdict(False, UNVERIFIED, detail={**detail, "why": "unbound_motion", "tool": tool})
    detail["target"] = list(target)
    radius = arguments.get("radius")
    radius = radius if isinstance(radius, (int, float)) and not isinstance(radius, bool) and radius > 0 else 0
    if tool == "move_to":
        stand = region.nearest(target)
        if stand == target:
            return Verdict(True, detail=detail)
        if math.dist(stand, target) <= radius:
            return Verdict(True, arguments={**arguments, "pos": list(stand), "radius": 0},
                           detail={**detail, "narrowed_to": list(stand)})
        return Verdict(False, OUTSIDE, detail={**detail, "why": "arrival_outside"})
    if region.reach(target) <= INTERACTION_RANGE:
        return Verdict(True, detail=detail)
    return Verdict(False, OUTSIDE, detail={**detail, "why": "target_out_of_reach_from_scope"})


def option_verdict(binding: Binding, *, source: Any, dimension: Any) -> Verdict:
    """A method offered for a need: kept when its known source can be touched from R; one
    whose next stand point lies outside R is not offered. A need with no known source keeps its option: each
    call of its program is checked again when it is committed."""
    region = binding.region
    if not binding.constraints or region is None:
        return ALLOW
    cell = foot_cell(source.get("pos") if isinstance(source, Mapping) and "pos" in source else source)
    if cell is None:
        return ALLOW
    detail = {"policy_rev": binding.rev, "digest": binding.digest, "source": list(cell),
              "constraint_ids": [row.cid for row in binding.constraints]}
    if dimension is not None and dimension_id(dimension) != region.dimension:
        return Verdict(False, OUTSIDE, detail={**detail, "why": "other_dimension"})
    if region.reach(cell) <= INTERACTION_RANGE:
        return Verdict(True, detail=detail)
    return Verdict(False, OUTSIDE, detail={**detail, "why": "source_out_of_reach_from_scope"})


def block_key(item_rev: Any, step: str, binding: Binding, facts: Any) -> tuple[Any, ...]:
    """(item_rev, method/step, relevant constraint digest, deciding facts): the identity of one block."""
    return (item_rev, step, binding.digest, json.dumps(facts, sort_keys=True, default=str))


STOP, MISSED = "stop", "missed"
CLIENT_EVENTS = {"scopeStop": STOP, "scopeMissed": MISSED, "scopeLanded": "landed"}
ROUTE = "scopeRoute"
ROUTE_FIELDS = ("route", "action_id", "version", "segment", "segments", "L_from", "L_to", "unit", "end", "d", "pos",
                "why", "policy_rev")
CLIENT_FIELDS = ("motion", "action_id", "setting", "policy_rev", "d_from", "d_to", "pos", "d", "max_d", "gap_ms")


@dataclass
class Motion:
    motion_id: str
    holder: str | None = None
    tool: str | None = None
    arguments: Mapping[str, Any] | None = None
    last_d: int | None = None
    last_at: float | None = None
    stopped: str | None = None              # stop / missed: the one stop it was sent
    max_d: int = 0
    unobserved: list[tuple[float, float]] = field(default_factory=list)
    # A dedicated return: the route the client bound (id, version, L left, whether it still holds), and
    # whether a sample in R was seen.
    route: dict[str, Any] | None = None
    inside: bool = False
    # Why its stop was not sent: harm came onto the Body while it moved (leaving_harm), so C let it go on.
    left: str | None = None

    def by_route(self) -> bool:
        return self.tool == RETURN and bool(self.route and self.route.get("ok")) and not self.inside


class BodyConstraints:
    """The store of C and its binding. Lock order: the Body's transition lock, then this one."""

    def __init__(self, trace: Any = None, *, clock: Callable[[], float] = time.monotonic,
                 watch_s: float = WATCH_S) -> None:
        self.trace = trace
        self.clock = clock
        self.watch_s = watch_s
        self._lock = threading.RLock()
        # One publish at a time, each sending the binding current when it runs, so the last one sent is the latest.
        self._publish_lock = threading.Lock()
        self._binding = NO_C
        # Told every new binding: the backend that watches it answers (watched, capability gap).
        self.publish: Callable[[Binding], tuple[bool, str | None]] | None = None
        self.on_change: list[Callable[[Binding, Binding, bool], None]] = []
        self.motions: dict[str, Motion] = {}
        self._blocks: dict[tuple[Any, ...], dict[str, Any]] = {}
        # (C digest, cell) where a dedicated return ended without entering R: not offered there again.
        self._returns_blocked: set[tuple[str | None, tuple[int, int, int] | None]] = set()

    def binding(self) -> Binding:
        return self._binding

    def _emit(self, event: str, **fields: Any) -> None:
        if self.trace is not None:
            try:
                self.trace.emit(event, **fields)
            except Exception:
                pass

    # -- updates -----------------------------------------------------------------------------------------
    def _changed(self, delta: Any, expected_rev: Any) -> tuple[Constraint, ...]:
        if not isinstance(expected_rev, int) or isinstance(expected_rev, bool):
            raise Rejected("invalid", "expected_rev is the policy_rev the change was written against")
        if expected_rev != self._binding.rev:
            raise Rejected("rev_mismatch", f"policy_rev is {self._binding.rev}, not {expected_rev}")
        if not isinstance(delta, Mapping) or not delta or not set(delta) <= {"add", "remove"}:
            raise Rejected("invalid", "a delta has add and/or remove")
        rows = {row.cid: row for row in self._binding.constraints}
        remove = delta.get("remove") or []
        if not isinstance(remove, list) or not all(isinstance(cid, str) for cid in remove):
            raise Rejected("invalid", "remove is a list of constraint ids")
        for cid in remove:
            if cid not in rows:
                raise Rejected("unknown_id", f"no constraint {cid!r}")
            del rows[cid]
        add = delta.get("add") or {}
        if not isinstance(add, Mapping):
            raise Rejected("invalid", "add maps an id to its box")
        now, rev = self.clock(), self._binding.rev + 1
        for cid, spec in add.items():
            if not isinstance(spec, Mapping) or not str(cid).strip():
                raise Rejected("invalid", "each added constraint is an object under its id")
            unknown = set(spec) - {"dimension", "min", "max", "until", "timeout_s", "applies_to"}
            if unknown:
                raise Rejected("invalid", f"unknown fields {sorted(unknown)}")
            if spec.get("applies_to", "all_normal") != "all_normal":
                raise Rejected("invalid", "applies_to is all_normal")
            dimension = dimension_id(spec.get("dimension"))
            if dimension is None:
                raise Rejected("invalid", "dimension is overworld, nether or end")
            lo, hi = _cell(spec.get("min"), "min"), _cell(spec.get("max"), "max")
            if any(a > b for a, b in zip(lo, hi)):
                raise Rejected("invalid", "min is not above max on any axis")
            timeout = spec.get("timeout_s")
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout < math.inf:
                raise Rejected("invalid", "timeout_s, the hard deadline in seconds, is required")
            rows[str(cid)] = Constraint(str(cid), Box(dimension, lo, hi), float(timeout), now + float(timeout),
                                        _until(spec.get("until")), rev)
        out = tuple(rows.values())
        if out and Binding(rev, out).region is None:
            raise Rejected("conflict", "the boxes share no cell in one dimension; nothing was applied")
        return out

    def apply(self, delta: Any, expected_rev: Any, *, via: str) -> dict[str, Any]:
        """Validate and accept one change whole, or refuse it whole. The receipt lists the scope, the objects,
        the revision, the deadlines, the strength, any capability gap and the contract."""
        with self._lock:
            try:
                rows = self._changed(delta, expected_rev)
            except Rejected as refused:
                self._emit(EVENT, op="refused", via=via, reason=refused.reason, detail=refused.detail,
                           policy_rev=self._binding.rev, expected_rev=expected_rev)
                return {"ok": False, "reason": refused.reason, "detail": refused.detail,
                        "policy_rev": self._binding.rev}
            old = self._binding
            self._set(rows, op="apply", via=via)
        new = self._publish(old)
        return {"ok": True, **self.receipt(new), "tightened": tighter(old, new)}

    def _set(self, rows: tuple[Constraint, ...], *, op: str, via: str, **why: Any) -> Binding:
        old = self._binding
        new = Binding(old.rev + 1, rows, "pending" if rows else "none", "monitor_unconfirmed" if rows else None)
        self._binding = new
        now = self.clock()
        for motion in self.motions.values():
            # Rebound: the next sample under the new C starts fresh. Its watch window starts with C: a change of
            # C keeps the window running, so a stretch already unobserved is still one.
            motion.last_d = None
            if not old.constraints:
                motion.last_at = now
        self._emit(EVENT, op=op, via=via, **why, **new.payload(self.clock()), previous_rev=old.rev,
                   tightened=tighter(old, new))
        return new

    def _publish(self, old: Binding) -> Binding:
        """Tell the watching backend the binding set now and the listeners what changed (outside the lock)."""
        publish = self.publish
        with self._publish_lock:
            new = self._binding
            if publish is not None:
                try:
                    watched, gap = publish(new)
                except Exception as exc:
                    watched, gap = False, f"publish_failed:{type(exc).__name__}"
                if new.constraints:
                    self.confirm(new.rev, watched, gap)
            elif new.constraints:
                self.confirm(new.rev, False, "no_monitor")
        new = self._binding
        for listener in list(self.on_change):
            try:
                listener(old, new, tighter(old, new))
            except Exception:
                pass
        return new

    def republish(self) -> None:
        """The client is back after a disconnect: it is told the binding now again, installed or cleared, and C is
        active only once it says it watches it."""
        if self._binding.rev:
            self._publish(self._binding)

    def confirm(self, rev: int, watched: bool, gap: str | None = None) -> None:
        """The backend says whether it watches revision rev. Only a watching backend makes C active; one
        without the capability leaves it pending with the gap said."""
        with self._lock:
            if self._binding.rev != rev or not self._binding.constraints:
                return
            self._binding = replace(self._binding, status="active" if watched else "pending",
                                    gap=None if watched else gap or "no_monitor")
            binding = self._binding
        self._emit(EVENT, op="confirm", policy_rev=rev, status=binding.status, capability_gap=binding.gap)

    def receipt(self, binding: Binding | None = None) -> dict[str, Any]:
        binding = self._binding if binding is None else binding
        return {"scope": binding.payload(self.clock()), "policy_rev": binding.rev, "status": binding.status,
                "unverified": binding.status == "pending", "contract": CONTRACT}

    def end_life(self) -> Binding:
        """Death ends the C its life set: every constraint is released at once."""
        with self._lock:
            binding = self._binding
            if not binding.constraints:
                return binding
            self._set((), op="release", via="death", released=[[row.cid, "death"] for row in binding.constraints])
        return self._publish(binding)

    def expire(self, facts: Mapping[str, Any]) -> Binding:
        """Release every constraint whose until holds on these facts or whose hard deadline passed. An until
        that reads unknown is sampled again next time; only the deadline ends it then."""
        from minebot.app import reflex_question as rq

        with self._lock:
            binding = self._binding
            if not binding.constraints:
                return binding
            now, kept, released, sampled = self.clock(), [], [], False
            for row in binding.constraints:
                if now >= row.deadline:
                    released.append((row.cid, "deadline"))
                    continue
                if isinstance(row.until, Mapping) and row.until.get("next_edge") == "day":
                    phase = rq.phase_of(facts)
                    if phase is not None and row.day_seen is not None and row.day_seen != "day" and phase == "day":
                        released.append((row.cid, "entered_day"))
                        continue
                    if phase is not None and phase != row.day_seen:
                        row, sampled = replace(row, day_seen=phase), True
                elif row.until is not None and guards.evaluate(row.until, facts) == guards.HOLDS:
                    released.append((row.cid, "until_holds"))
                    continue
                kept.append(row)
            if not released:
                if sampled:
                    self._binding = replace(binding, constraints=tuple(kept))
                return self._binding
            self._set(tuple(kept), op="release", via="expire", released=[list(row) for row in released])
        return self._publish(binding)

    # -- blocks ------------------------------------------------------------------------------------------
    def block(self, key: tuple[Any, ...], reason: str, **detail: Any) -> bool:
        """Record one block (not a failure); the same key is recorded once. True when it was new."""
        if reason not in REASONS:
            raise ValueError(reason)
        with self._lock:
            if key in self._blocks:
                return False
            self._blocks[key] = {"reason": reason, **detail}
            while len(self._blocks) > 512:
                self._blocks.pop(next(iter(self._blocks)))
        self._emit(BLOCK_EVENT, reason=reason, item_rev=key[0], step=key[1], digest=key[2], facts=key[3],
                   policy_rev=self._binding.rev, **detail)
        return True

    # -- the run monitor ---------------------------------------------------------------------------------
    def start_motion(self, motion_id: str, *, holder: str | None, tool: str | None,
                     arguments: Mapping[str, Any] | None = None) -> None:
        """Watch one ordinary motion; its watch window runs from now, so a first sample that never comes is
        closed out like a late one."""
        with self._lock:
            self.motions[motion_id] = Motion(motion_id, holder, tool, dict(arguments or {}), last_at=self.clock())

    def client_event(self, name: str, data: Mapping[str, Any]) -> list[str]:
        """The client's own monitor (every tick) stopped a motion, closed one out on a missed stretch, or says
        where the Body landed after a stop. The stop's input and the landing are separate rows. A route fact of a
        dedicated return is judged here too; the motions it no longer covers are returned, to be stopped."""
        if name == ROUTE:
            return self._route(data)
        op = CLIENT_EVENTS.get(name)
        if op is None:
            return []
        with self._lock:
            if op != "landed":
                for motion in self.motions.values():
                    motion.stopped = motion.stopped or op
                    if isinstance(data.get("d_to"), int):
                        motion.max_d = max(motion.max_d, data["d_to"])
        self._emit(MONITOR_EVENT, op=op, via="client", **{key: data.get(key) for key in CLIENT_FIELDS if key in data})
        return []

    def _route(self, data: Mapping[str, Any]) -> list[str]:
        """One route fact of the client's dedicated return (bind, replan, segment, inside, closed), kept on the
        return motion and judged against C here as well: a version ends in R and is no longer than L left; a
        completed segment leaves L strictly shorter. A fact that breaks this ends the route's cover."""
        op, to = data.get("op"), data.get("L_to")
        stop: list[str] = []
        with self._lock:
            region = self._binding.region
            for motion in self.motions.values():
                # The return motion this route belongs to: the one bound to it, or one not bound yet.
                if motion.tool != RETURN or (motion.route is not None and motion.route.get("id") != data.get("route")):
                    continue
                route = motion.route or {}
                now = route.get("remaining")
                if op in ("bind", "replan"):
                    end = foot_cell(data.get("end"))
                    ok = (isinstance(to, int) and end is not None and region is not None and region.contains(end)
                          and (now is None or to <= now))
                elif op == "inside":
                    # The entry into R, bound route or not (the client may sample d = 0 before it binds one): from
                    # here the box rules apply.
                    ok = data.get("d") == 0
                elif op == "segment":
                    ok = isinstance(to, int) and isinstance(now, int) and to < now
                else:
                    ok = False
                motion.route = {"id": data.get("route"), "version": data.get("version"),
                                "remaining": to if ok else now, "ok": ok and op != "inside",
                                "why": data.get("why") if op == "closed" else None if ok else f"{op}_not_held"}
                if op == "inside" or data.get("d") == 0:
                    motion.inside = True
                if not ok and op != "closed" and motion.stopped is None:
                    motion.stopped = "route_lost"
                    stop.append(motion.motion_id)
                self._emit(ROUTE_EVENT, op=op, motion=motion.motion_id, held=ok,
                           **{key: data.get(key) for key in ROUTE_FIELDS if key in data})
        return stop

    def return_blocked(self, binding: Binding, cell: tuple[int, int, int] | None) -> bool:
        return (binding.digest, cell) in self._returns_blocked

    def return_ended(self, motion: Motion, result: Mapping[str, Any], item_rev: Any = None) -> Mapping[str, Any]:
        """The end of a dedicated return. It counts as done only on the client's fresh sample at its end with
        d = 0 in R under the binding now. A return something else stopped is offered again; any other end is a
        block, recorded once per (C, cell, cause), and the return is not offered again from that cell under
        that C."""
        from minebot.app import reflex_question as rq

        binding = self._binding
        metrics = result.get("metrics") if isinstance(result.get("metrics"), Mapping) else {}
        said = metrics.get("scope") if isinstance(metrics.get("scope"), Mapping) else {}
        route = metrics.get("return_route") if isinstance(metrics.get("return_route"), Mapping) else {}
        cell = foot_cell(said.get("pos") or metrics.get("position") or metrics.get("pos"))
        region = binding.region
        fresh = (said.get("d") == 0 and said.get("policy_rev") == binding.rev and cell is not None
                 and region is not None and region.contains(cell))
        if result.get("success") and fresh:
            self._emit(ROUTE_EVENT, op="returned", motion=motion.motion_id, route=route.get("route"), d=0,
                       fresh=True, position=list(cell), policy_rev=binding.rev)
            with self._lock:
                self._returns_blocked = {key for key in self._returns_blocked if key[0] != binding.digest}
            return result
        why = route.get("why") or ("no_fresh_inside_sample" if result.get("success") else result.get("reason"))
        reason = CHANGED if result.get("reason") == CHANGED or why == "scope_revised" else UNVERIFIED
        self._emit(ROUTE_EVENT, op="ended", motion=motion.motion_id, route=route.get("route"), why=why,
                   cause=result.get("reason"), d=said.get("d"), fresh=False,
                   position=list(cell) if cell is not None else None, policy_rev=binding.rev)
        if result.get("reason") in rq._STOPPED_FROM_OUTSIDE:
            # Protection or a stop took the Body from the return: its cause is said, and it is chosen again.
            return result
        with self._lock:
            self._returns_blocked.add((binding.digest, cell))
        self.block(block_key(item_rev, RETURN, binding, {"cell": list(cell) if cell else None, "why": why}),
                   reason, tool=RETURN, why=why, dispatched=True)
        if result.get("success"):
            return {**result, "success": False, "reason": UNVERIFIED,
                    "metrics": {**metrics, "scope_block": True, "why": why}}
        return result

    def end_motion(self, motion_id: str) -> Motion | None:
        with self._lock:
            motion = self.motions.pop(motion_id, None)
        if motion is not None and (motion.max_d or motion.stopped or motion.unobserved):
            self._emit(MONITOR_EVENT, op="end", motion=motion_id, max_d=motion.max_d, stopped=motion.stopped,
                       unobserved=[[round(a, 3), round(b, 3)] for a, b in motion.unobserved],
                       policy_rev=self._binding.rev)
        return motion

    def sample(self, motion_id: str, position: Any, dimension: Any, *, at: float | None = None) -> str | None:
        """One position sample of one ordinary motion: stop on an outward transition, missed when the gap to
        the last sample is longer than the watch window, else None. Each motion is sent at most one stop; the
        caller sends it."""
        at = self.clock() if at is None else at
        with self._lock:
            motion = self.motions.get(motion_id)
            region = self._binding.region
            cell = foot_cell(position)
            if motion is None or region is None or cell is None or dimension_id(dimension) != region.dimension:
                return None
            d = region.d(cell)
            before, last_at = motion.last_d, motion.last_at
            motion.last_d, motion.last_at = d, at
            motion.max_d = max(motion.max_d, d)
            by_route = motion.by_route()
            if motion.tool == RETURN and d == 0:
                motion.inside = True
            verdict = None
            if last_at is not None and at - last_at > self.watch_s:
                motion.unobserved.append((last_at, at))
                verdict = MISSED
            elif not by_route and before is not None and ((before == 0 and d > 0) or (before > 0 and d > before)):
                verdict = STOP
            if verdict is None or motion.stopped is not None:
                return None
            motion.stopped = verdict
            rev = self._binding.rev
        self._emit(MONITOR_EVENT, op=verdict, motion=motion_id, tool=motion.tool, holder=motion.holder,
                   d_from=before, d_to=d, position=list(cell), policy_rev=rev, at=round(at, 3),
                   unobserved=[round(last_at, 3), round(at, 3)] if verdict == MISSED and last_at is not None else None)
        return verdict

    def overdue(self, now: float | None = None) -> list[str]:
        """Motions with no sample for longer than the watch window: closed out apart, each once. With no C
        nothing is sampled, so nothing is overdue."""
        now = self.clock() if now is None else now
        out: list[Motion] = []
        with self._lock:
            for motion in self.motions.values() if self._binding.constraints else ():
                if motion.stopped is None and motion.last_at is not None and now - motion.last_at > self.watch_s:
                    motion.stopped = MISSED
                    motion.unobserved.append((motion.last_at, now))
                    out.append(motion)
            rev = self._binding.rev
        for motion in out:
            self._emit(MONITOR_EVENT, op=MISSED, motion=motion.motion_id, tool=motion.tool, holder=motion.holder,
                       d_from=motion.last_d, d_to=None, position=None, policy_rev=rev, at=round(now, 3),
                       unobserved=[round(motion.unobserved[-1][0], 3), round(now, 3)])
        return [motion.motion_id for motion in out]

    def landed(self, motion_id: str, position: Any, *, via: str) -> None:
        """Where the Body stood once the stop of a motion settled: recorded apart from the stop's input."""
        region = self._binding.region
        cell = foot_cell(position)
        self._emit(MONITOR_EVENT, op="landed", motion=motion_id, via=via,
                   position=list(cell) if cell is not None else None,
                   d=region.d(cell) if region is not None and cell is not None else None,
                   policy_rev=self._binding.rev)


def tighter(old: Binding, new: Binding) -> bool:
    """Whether the new binding leaves out some cell the old one allowed (adding C to none is tightening;
    removing it, or widening, is not)."""
    if not new.constraints:
        return False
    if not old.constraints:
        return True
    before, after = old.region, new.region
    return before is None or after is None or not after.covers(before)


CONTRACT = ("Ordinary movement is filtered and watched; a move found leaving the scope is asked to stop. "
            "Coming back in is optional. Nothing guarantees a return or a closed room.")


def blocked_result(verdict: Verdict, *, dispatched: bool, partial: Any = None) -> dict[str, Any]:
    """The script's view of a restriction: ok False, the constraint ids, why, the revision, whether it was
    dispatched, any partial effect, where the Body stands and whether it is really outside."""
    detail = dict(verdict.detail)
    return {"scope_block": True, "constraint_ids": detail.get("constraint_ids"),
            "policy_rev": detail.get("policy_rev"), "dispatched": dispatched, "partial": partial,
            "position": detail.get("position"), "outside": bool(detail.get("d")), "why": detail.get("why")}
