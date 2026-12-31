"""Abstract Body adapter for the validated real-client + Baritone tuple.

This module is the first production-facing seam above the disposable client
probe.  It deliberately maps semantic Body actions to bounded upstream
Baritone processes; it does not expose Baritone internals as model tools and
it never falls back to the server FakePlayer implementation.
"""

from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import logging
import math
import re
import threading
import time
from typing import Any, Mapping

from minebot.contract import BodyState, Event, PerceptionResult, Result
from minebot.contract.messages import SAMPLE_FIELDS, bag_slots_used, optional_bool, sample_metadata
from minebot.contract import Action
from minebot.contract.execution import (
    WALK_FROM, RECEIPT_GRACE_S, current_tool_observation, current_walk_look_down, execution_checkpoint, remaining_s,
)
from minebot.game.errors import BodyActionTimeoutError
from minebot.game.real_client_ipc import (
    SCOPE_EXEMPT, RealClientIpc, RealClientIpcError, RealClientNotAccepted, RealClientRejected, RealClientTerminal,
)
from minebot.game.real_client_protocol import RealClientProtocolError


LOG = logging.getLogger(__name__)

_CAPABILITY_GAP = "capability_unavailable"
# Native progress keys sent for observers (the live panel); never Body state.
_OBSERVER_ONLY_FIELDS = frozenset({"lite", "world_edits", "path_events", "last_path_event", "screen_work"})
# The archive keeps confirmed world edits with each action result for inspection.
WORLD_EDIT_RECEIPT = "world_edit_receipt"
# Refusals about the Body's moment, not the request: the same request can
# start once the running action ends or the client is ready.
_TRANSIENT_REFUSALS = frozenset({"body_busy", "client_not_ready"})


_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


@dataclass(frozen=True)
class RealClientCapability:
    """One semantic capability exposed by this Body adapter."""

    name: str
    process: str
    status: str
    note: str


_CAPABILITIES: tuple[RealClientCapability, ...] = (
    RealClientCapability("navigate", "custom_goal", "verified", "GoalBlock, GoalXZ, and GoalNear"),
    RealClientCapability("mine_resource", "mine", "verified", "Inventory-delta verified resource mining"),
    RealClientCapability("get_to_block", "get_to_block", "verified", "Reach and interaction state are observed"),
    RealClientCapability("explore", "explore", "callable", "Long-lived process with cancellation; no finite completion"),
    RealClientCapability("follow_entity", "follow", "verified", "Named/type target approach and cancellation"),
    RealClientCapability("pickup_items", "follow_pickup", "verified", "Dropped-item pickup with inventory delta"),
    RealClientCapability("farm_area", "farm", "verified", "Mature crop harvest in the validated fixture"),
    RealClientCapability("build_structure", "builder", "verified", "72-block multilayer fill with every block checked; file builder and pause/resume tested separately"),
    RealClientCapability("clear_area", "builder_clear", "verified", "Clear-area world verification"),
    RealClientCapability("elytra_travel", "elytra", "verified", "250-block drop-start flight and raised-platform landing; server position checked"),
    RealClientCapability("baritone_settings", "settings", "adapter", "Bounded settings mutation through the client seam"),
    RealClientCapability("explore_filter", "explore_filter", "adapter", "JSON filter application through the client seam"),
    RealClientCapability("builder_controls", "builder", "adapter", "Pause/resume applied; open-editor bridges report schematica_not_installed/litematica_not_installed for this tuple"),
    RealClientCapability("builder_file", "builder", "verified", "Sponge v2 file: 80-block doorway house; all 100 solid/air cells checked. Other file formats not exercised"),
    RealClientCapability("elytra_controls", "elytra", "adapter", "Repack and reset controls; drop-start flight verified separately"),
    RealClientCapability("get_to_block_controls", "get_to_block", "verified", "Active get process blacklisted its nearest chest and reached the second chest; inactive use is rejected"),
    RealClientCapability("builder_inspection", "builder", "adapter", "Placeable-block and layer inspection"),
    RealClientCapability("builder_selections", "selection", "adapter", "Builder selection add, clear, and geometry transforms"),
    RealClientCapability("body_primitives", "minecraft_client", "adapter", "Native jump, look, use, combat attempt, inventory, block and crop actions"),
    RealClientCapability("world_reads", "minecraft_client", "adapter", "Authoritative client-world block and entity snapshots"),
    RealClientCapability("engage_entity", "client_combat", "verified", "Named moving zombie at 20 blocks killed; closer decoy remained undamaged"),
    RealClientCapability("ranged_attack", "client_combat", "verified", "Agent ranged_attack: backpack bow/crossbow hits, closer decoy untouched, concrete missing ammunition; directed cancel proof"),
    RealClientCapability("craft_item", "client_inventory_menu", "verified", "64 sticks, 8 tables, 2 cakes with 6 bucket remainders; native recipe stack limits and batches verified"),
    RealClientCapability("container_transfer", "client_menu", "verified", "96 diamonds out of a chest, 80 back across slots; capacity refusal verified separately"),
    RealClientCapability("furnace_transfer", "client_furnace_menu", "verified", "Raw iron input/fuel/cooking/output/reclaim lifecycle and idle fuel clear fixtures"),
    RealClientCapability("handoff_item", "client_inventory", "verified", "80-item cross-stack handoff: server receiver 80, sender 16 from 96; two real clients"),
    RealClientCapability("explore_frontier", "custom_goal", "verified", "One search walking toward unseen ground while looking, coverage cells in and out, ends on a match, budget or no route (GameTests exploreFindsFarEntity, exploreFindsFarBlock, exploreEndsOnBudget)"),
    RealClientCapability("keep_moving", "custom_goal", "verified", "Points inside a circle away from drops, recent hurts and clouds; walked by Baritone without breaking or placing until cancelled (GameTest keepMovingStaysSafe)"),
    RealClientCapability("set_movement", "client_leg_mode", "verified", "Leg mode held by the client: shots, eating and the shield run on top; other actions hold the legs and they resume once Python commits the resume; ends with movement_ended when the Body cannot move (GameTests legs*)"),
    RealClientCapability("vertical_recovery", "custom_goal", "verified", "Agent down/up/surface tools: grounded shaft results and chosen scaffold; directed cancel proof; mutations require disposable-world opt-in"),
)
CAPABILITY_REGISTRY: Mapping[str, RealClientCapability] = {item.name: item for item in _CAPABILITIES}

UNSUPPORTED_CAPABILITIES: Mapping[str, str] = {
    "navigationMutationDecision": "This is the frozen server proposal action; the real client route has no equivalent server proposal owner.",
    "baritoneCommand": "The generic Baritone command manager has no typed Body result semantics; expose individual commands only after their result contract is adapted.",
    "spawn": "The real client process is owned by its launcher; Body does not create or destroy a Minecraft client process.",
    "despawn": "The real client process is owned by its launcher; Body does not terminate a Minecraft client process.",
}


PENDING_HISTORY_LIMIT = 64
EVENT_LOG_LIMIT = 512
CONTAINER_PAGES_LIMIT = 64
# Half-width of the client state query around the player. Fixed entities
# currently tracked by the client are also included beyond this box.
ENTITY_SNAPSHOT_RADIUS = 64
LIFECYCLE_SEEN_LIMIT = 1024


@dataclass
class _PendingAction:
    action: Action
    done: threading.Event
    terminal: Event | None = None
    observation: Any = None
    # The caller's scope exemption (a real E or an instinct): the action runs on a thread of its own, which does
    # not inherit the caller's context, and the client must still be told.
    scope_exempt: bool = False
    observer_errors: int = 0
    late_terminal: Event | None = None
    world_edits: list[dict[str, Any]] = field(default_factory=list)


class RealClientBody:
    """Body-contract adapter backed by one real Minecraft client process.

    The IPC command is executed by a worker so ``interrupt`` can send a
    cancellation while Baritone is still pathing.  The IPC transport owns one
    correlated reader, so state and world reads remain safe while a physical
    action is active.
    """

    max_block_cells_per_snapshot = 512

    def __init__(self, bot_name: str, ipc: RealClientIpc) -> None:
        self.bot_name = bot_name
        self.ipc = ipc
        self.last_seq = 0
        self.event_log: list[Event] = []
        self._lock = threading.RLock()
        self._active: _PendingAction | None = None
        # The action the latest interrupt asked to stop: its own native
        # terminal says when it stopped (confirm_control_idle).
        self._stopping: _PendingAction | None = None
        self._control_unknown = False
        self._pending: OrderedDict[str, _PendingAction] = OrderedDict()
        self._event_queue: list[Event] = []
        self._last_state_payload: dict[str, Any] | None = None
        self._snapshot_cells: dict[tuple[int, int, int], dict] = {}
        self.snapshot_version = 0
        self._ready_lock = threading.Lock()
        self._ready = False
        self._container_pages: OrderedDict[tuple[int, int, int], dict[str, Any]] = OrderedDict()
        self._lifecycle_seen: OrderedDict[tuple[str, int], None] = OrderedDict()
        self._lifecycle_listeners: list[Any] = []
        self._connection_lost = False
        self._connections_restored = 0
        self._block_observer = None
        # set_walk_gaze persists across walks until the Agent changes it or the player dies.
        self._walk_look_down = False
        # A death turned the setting off and the Agent has not set it since:
        # STATE keeps saying so (frames say the world as it is now; a death
        # notice is said once and can be missed).
        self._walk_gaze_reset_by_death = False
        # The Agent's standing eyes setting (set_walk_gaze keep_off_faces): the
        # eyes kept off the face of any creature a look angers, in walks, shots
        # and uses alike, until the Agent turns it off or the Body dies.
        self._eyes_off_faces = False
        # The Agent's standing setting: the Body stays in a place that takes
        # health instead of stepping out by itself, until the Agent turns it
        # back or the Body dies.
        self._stays_in_hurt = False
        self._guards_shots = True
        self._no_cushion = False
        # Why the Agent's keep_moving was lost (death, disconnected, ended, a refusal) while it has not set
        # the legs since: STATE says the legs stopped and why.
        self._movement_lost: str | None = None
        # A disconnect lost the legs: the client is stood when it is back.
        self._stand_when_back = False
        # The legs' authority (the runtime's commit_next.Legs): it hears what ends a committed leg setting
        # and answers the client's ask after each pause. None: no pause is ever answered, the legs stay paused.
        self.leg_authority: Any = None
        # Told each state snapshot ("state", data) and each report of the client's scope monitor (name, data).
        self.scope_listener: Any = None
        self._walk_gaze_listeners: list[Any] = []
        listener = getattr(self.ipc, "set_event_listener", None)
        if callable(listener):
            listener(self._on_lifecycle_event)

    def look(self, mode: str = "first") -> dict[str, Any]:
        """Capture the client's render buffer without claiming a Body action."""
        self._ensure_connected()
        return self.ipc.look(mode)

    @property
    def walk_look_down(self) -> bool:
        """The Agent's standing walk gaze: True while every walk looks at the ground."""
        return self._walk_look_down

    def set_walk_look_down(self, on: bool, *, cause: str) -> bool:
        """Set the standing walk gaze; returns the earlier value. Listeners hear each change."""
        with self._lock:
            was, self._walk_look_down = self._walk_look_down, bool(on)
            self._walk_gaze_reset_by_death = cause == "reset_on_death" and was
        if was != bool(on):
            for listener in list(self._walk_gaze_listeners):
                listener(on=bool(on), cause=cause)
        if cause != "reset_on_death":
            # The client holds the gaze too, so it also holds while the Body
            # stands; a death resets it there.
            try:
                self.ipc.action("setGaze", {"look_down": bool(on)},
                                action_id=f"gaze-{_short_id()}", timeout_ms=5000)
            except Exception as exc:  # the per-walk look_down still carries it
                logging.getLogger(__name__).warning("setGaze failed: %s", exc)
        return was

    @property
    def eyes_off_faces(self) -> bool:
        """The Agent's standing eyes setting: True while the eyes are kept off faces a look angers."""
        return self._eyes_off_faces

    def set_eyes_off_faces(self, on: bool, *, cause: str) -> bool:
        """Set the standing eyes setting; returns the earlier value. A death
        turns it off in the client too, so a reset only clears it here."""
        with self._lock:
            was, self._eyes_off_faces = self._eyes_off_faces, bool(on)
        if cause != "reset_on_death":
            try:
                self.ipc.action("setGaze", {"off_faces": bool(on)},
                                action_id=f"gaze-{_short_id()}", timeout_ms=5000)
            except Exception as exc:
                logging.getLogger(__name__).warning("setGaze failed: %s", exc)
        return was

    @property
    def leaves_hurting_places(self) -> bool:
        """True while the Body steps out of a place that takes health by itself (the default)."""
        return not self._stays_in_hurt

    def _confirm_instinct(self, name: str, on: bool, cause: str) -> None:
        if cause == "reset_on_death":
            return  # The client has already performed its own reset.
        try:
            terminal = self.ipc.action("setInstincts", {name: on},
                                       action_id=f"instincts-{_short_id()}", timeout_ms=5000)
        except Exception as exc:
            raise RuntimeError(f"{name}: {type(exc).__name__}") from exc
        if (not terminal.completed or terminal.reason != "instincts_set"
                or (name in terminal.payload and terminal.payload[name] is not on)):
            raise RuntimeError(f"{name}: client did not confirm {on}")

    def set_leave_hurting_places(self, on: bool, *, cause: str) -> bool:
        """Set whether the Body steps out of a place that takes health by itself;
        returns the earlier value. A death turns it back on in the client too."""
        self._confirm_instinct("leave_hurting_places", bool(on), cause)
        with self._lock:
            was, self._stays_in_hurt = not self._stays_in_hurt, not bool(on)
        return was

    def set_surface_for_air(self, on: bool, *, cause: str) -> bool:
        """Set whether the Body rises for air by itself at a third of its air left (the default) or only once
        drowning starts; returns the earlier value. A death turns it back on in the client too."""
        self._confirm_instinct("surface_for_air", bool(on), cause)
        with self._lock:
            was, self._holds_breath = not getattr(self, "_holds_breath", False), not bool(on)
        return was

    def set_cushion_falls(self, on: bool, *, cause: str) -> bool:
        """Set whether the Body pours water under a fall that would kill it, by
        itself (the default); returns the earlier value. A death turns it back
        on in the client too."""
        self._confirm_instinct("cushion_falls", bool(on), cause)
        with self._lock:
            was, self._no_cushion = not self._no_cushion, not bool(on)
        return was

    @property
    def guards_shots(self) -> bool:
        """Whether the Agent wants shield cover between actions and on foot."""
        return self._guards_shots

    def set_guard_shots(self, on: bool, *, cause: str) -> bool:
        """Set shield cover while idle, on foot or between draws. Return the previous setting.
        On by default and after death.
        """
        self._confirm_instinct("guard_shots", bool(on), cause)
        with self._lock:
            was, self._guards_shots = self._guards_shots, bool(on)
        return was

    def retarget_running(self, execution_id: str, target: str) -> dict[str, Any]:
        """Give the running engage another target in place: no
        stop, no settle, no new claim. {"ok": True}, or {"ok": False, "reason"}
        when the action has ended, takes no target, or the target is not seen."""
        target_id = str(target).strip()
        if not _UUID.fullmatch(target_id):
            # The same selector engage_entity takes (a fact id, a name, a kind),
            # bound to one creature here as the engage binds it.
            from minebot.game.entity_target import resolve_entity_target

            try:
                resolved = resolve_entity_target(self, target_id, radius=64)
            except ValueError:
                return {"ok": False, "reason": "missing_target"}
            if not hasattr(resolved, "target_uuid"):
                return {"ok": False, "reason": str(getattr(resolved, "reason", "") or "target_not_found")}
            target_id = str(resolved.target_uuid)
        return self._adjust("retarget", execution_id, target_id=target_id)

    def step_running(self, execution_id: str, pos: tuple[int, int, int]) -> dict[str, Any]:
        """Request a short ground step. Acceptance does not imply arrival."""
        return self._adjust("sidestep", execution_id, target=list(pos))

    def _adjust(self, kind: str, execution_id: str, **fields) -> dict[str, Any]:
        try:
            reply = self.ipc.control(kind, action_id=str(execution_id), **fields)
        except RealClientRejected as exc:
            return {"ok": False, "reason": str(exc) or "rejected"}
        except RealClientIpcError as exc:
            return {"ok": False, "reason": f"transport:{type(exc).__name__}"}
        if reply.get("ok") is True:
            return {"ok": True}
        return {"ok": False, "reason": str(reply.get("reason") or "refused")}

    def set_movement(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """The Body's leg mode, held by the client under its commit:
        keep_moving goes on through hand actions until it is replaced, the Body dies, or it cannot move
        (a movement_ended event). After any other action the client asks again and walks only on a
        resume commit (answer_legs). A client that would walk again unasked is stood and refused."""
        try:
            terminal = self.ipc.action("setMovement", dict(params),
                                       action_id=f"movement-{_short_id()}", timeout_ms=5000)
        except Exception:
            self._legs_lost("movement_not_set")
            raise
        with self._lock:
            self._movement_lost, self._stand_when_back = None, False
        payload = dict(terminal.payload)
        movement = payload.get("movement") if isinstance(payload.get("movement"), Mapping) else {}
        if params.get("mode") == "keep_moving" and movement.get("resume") != "on_grant":
            self.ipc.action("setMovement", {"mode": "stand"}, action_id=f"movement-{_short_id()}", timeout_ms=5000)
            self._legs_lost(LEGS_RESUME_UNASKED)
            return {**payload, "movement": {"mode": "stand"}, "refused": LEGS_RESUME_UNASKED}
        return payload

    def _legs_lost(self, reason: str) -> None:
        """The committed setting is gone: the authority forgets it, and a lost keep_moving is said in STATE."""
        authority = self.leg_authority
        gone = authority.lose(reason) if authority is not None else None
        if gone is not None and gone.mode == "keep_moving":
            with self._lock:
                self._movement_lost = reason
                self._stand_when_back = self._stand_when_back or reason == "disconnected"

    def _stand_if_owed(self) -> None:
        """The client is reachable (it is ready, or it sends state): a stand owed since a disconnect lost the legs
        goes now, off the reader thread, since it is a request whose reply this thread reads. One that failed is
        owed again and goes with the next state."""
        with self._lock:
            stand, self._stand_when_back = self._stand_when_back, False
        if stand:
            threading.Thread(target=self._stand_back, name="legs-stand", daemon=True).start()

    def _stand_back(self) -> None:
        """The client is reachable after a disconnect lost the legs: it stands, whatever it still holds."""
        try:
            self.ipc.action("setMovement", {"mode": "stand"}, action_id=f"movement-{_short_id()}", timeout_ms=5000)
        except Exception:
            with self._lock:
                self._stand_when_back = True

    def answer_legs(self, asked: Mapping[str, Any], *, via: str = "client") -> None:
        """An ask after a pause (the client's, or a held one decided again when the lease changed): the
        authority's resume commit goes down, or nothing does and the legs stay paused."""
        authority = self.leg_authority
        grant = authority.ask(asked, via=via) if authority is not None else None
        if grant is None:
            return
        try:
            self.ipc.action("resumeLegs", grant.wire(), action_id=f"legs-{_short_id()}", timeout_ms=5000)
            refused = None
        except Exception as exc:
            refused = str(exc) or type(exc).__name__
        authority.answered(grant, refused)

    def _tell_scope(self, name: str, data: Any) -> None:
        listener = self.scope_listener
        if listener is not None and isinstance(data, Mapping):
            try:
                listener(name, data)
            except Exception:
                pass

    def set_scope(self, binding: Any) -> tuple[bool, str | None]:
        """C as the client watches it (body_constraints.Binding): its region at its revision, or none. The
        client says whether its monitor watches that revision; only then is C active."""
        payload = binding.payload()
        params = {"policy_rev": payload["policy_rev"], "digest": payload["digest"],
                  "constraint_ids": [row["id"] for row in payload["constraints"]], "region": payload["region"],
                  "watch_ms": int(payload["watch_s"] * 1000)}
        terminal = self.ipc.action("setScope", params, action_id=f"scope-{_short_id()}", timeout_ms=5000)
        said = terminal.payload.get("scope_set") if isinstance(terminal.payload, Mapping) else None
        if not isinstance(said, Mapping):
            return False, "client_without_scope_monitor"
        if said.get("policy_rev") != payload["policy_rev"] or said.get("monitor") is not True:
            return False, "client_did_not_confirm_revision"
        return True, None

    def set_posture(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """The Agent's posture (body_posture.py): what the Body prices a step by and ends some actions by.
        Each key given is changed, null clears one; the client says posture_set."""
        terminal = self.ipc.action("setPosture", dict(params), action_id=f"posture-{_short_id()}", timeout_ms=5000)
        return dict(terminal.payload)

    def add_walk_gaze_listener(self, listener: Any) -> None:
        self._walk_gaze_listeners.append(listener)

    def add_lifecycle_listener(self, listener: Any) -> None:
        with self._lock:
            if listener not in self._lifecycle_listeners:
                self._lifecycle_listeners.append(listener)
            # Replay persisted native edges to a newly entered Body loop.
            events = [event for event in self.event_log if event.name in {
                "death", "respawned", "world_ready", "world_disconnected"}]
        for event in events:
            listener(event)

    def remove_lifecycle_listener(self, listener: Any) -> None:
        with self._lock:
            if listener in self._lifecycle_listeners:
                self._lifecycle_listeners.remove(listener)

    def _on_lifecycle_event(self, payload: Mapping[str, Any]) -> None:
        if payload.get("name") == "state_snapshot":
            self._merge_state_payload(payload["data"])
            self._tell_scope("state", payload["data"])
            self._stand_if_owed()
            return
        if payload.get("name") in SCOPE_EVENTS:
            self._tell_scope(str(payload["name"]), payload.get("data") or {})
            return
        if payload.get("name") == "legs_resume_wanted":
            # Answered off the reader thread: the answer is a request whose reply this thread reads.
            threading.Thread(target=self.answer_legs, args=(dict(payload.get("data") or {}),),
                             name="legs-resume", daemon=True).start()
            return
        if payload.get("name") not in {"death", "respawned", "world_ready", "world_disconnected", "movement_ended"}:
            return
        if payload.get("name") == "death" and (payload.get("data") or {}).get("movement_reset"):
            with self._lock:
                self._movement_lost = "death"
        if (payload.get("data") or {}).get("source") == "python_ipc" and payload.get("name") == "world_disconnected":
            # A new connection talks to a client that has to say ready again.
            self._ready = False
            self._connection_lost = True
        native_id = (str(payload.get("epoch") or ""), int(payload.get("seq") or 0))
        with self._lock:
            if native_id in self._lifecycle_seen:
                return
            self._lifecycle_seen[native_id] = None
            while len(self._lifecycle_seen) > LIFECYCLE_SEEN_LIMIT:
                self._lifecycle_seen.popitem(last=False)
            if payload["name"] == "world_disconnected":
                self._merge_state_payload({}, clear_missing=True)
            else:
                self._merge_state_payload(payload.get("data") or {})
            event = Event(seq=self._next_seq(), tick=int(payload.get("tick") or 0),
                          bot=self.bot_name, name=str(payload["name"]),
                          data={**dict(payload.get("data") or {}), "native_epoch": native_id[0],
                                "native_seq": native_id[1]})
            self.event_log.append(event)
            self._event_queue.append(event)
            listeners = list(self._lifecycle_listeners)
        lost = _LEGS_LOST_BY.get(event.name)
        if lost is not None:
            self._legs_lost(lost)
        if event.name == "world_ready":
            self._stand_if_owed()
            # Off the reader thread: telling the scope again is a request whose reply this thread reads.
            threading.Thread(target=self._tell_scope, args=("ready", {}), name="scope-ready", daemon=True).start()
        for listener in listeners:
            listener(event)

    @property
    def capabilities(self) -> Mapping[str, RealClientCapability]:
        return CAPABILITY_REGISTRY

    def capability_manifest(self) -> list[dict[str, str]]:
        return [
            {
                "name": capability.name,
                "process": capability.process,
                "status": capability.status,
                "note": capability.note,
            }
            for capability in _CAPABILITIES
        ]

    def unsupported_capability_manifest(self) -> list[dict[str, str]]:
        return [
            {"action": action, "reason": reason}
            for action, reason in sorted(UNSUPPORTED_CAPABILITIES.items())
        ]

    def _ensure_connected(self) -> None:
        restored = False
        with self._ready_lock:
            self.ipc.connect()
            wait_ready = getattr(self.ipc, "wait_ready", None)
            if not self._ready and callable(wait_ready):
                wait_ready()
                self._ready = True
                restored, self._connection_lost = self._connection_lost, False
        if restored:
            # A client still in its world replays only the world_ready it
            # already sent, which is deduplicated; the new handshake is the
            # evidence that the Body is back.
            self._connections_restored += 1
            self._on_lifecycle_event({"name": "world_ready", "epoch": "python-ipc-ready",
                                      "seq": self._connections_restored,
                                      "data": {"reason": "client_connection_restored", "source": "python_ipc"}})

    def world_identity(self) -> str:
        """Return the client dimension as the session's stable world scope.

        A launcher may provide a stronger world id through the session config;
        the dimension fallback keeps the shared runtime namespace deterministic
        without inventing a server-side seed or pretending the client owns it.
        """
        state = self._state_payload()
        return f"real-client:{state.get('dimension') or 'unknown'}"

    def cached_reflex_facts(self) -> dict[str, Any]:
        """Latest client observations, without a state request or an Agent surroundings projection."""
        with self._lock:
            facts = dict(self._last_state_payload or {})
        facts.pop("spatial_sense", None)
        return facts

    def known_dimension(self) -> str | None:
        """Dimension from the last state the client sent; no IPC round trip."""
        with self._lock:
            payload = self._last_state_payload or {}
        dimension = payload.get("dimension")
        return dimension if isinstance(dimension, str) and dimension else None

    def set_block_observer(self, observer) -> None:
        """Report observed blocks and confirmed edits, including those inside transactions."""
        self._block_observer = observer

    def get_state(self) -> BodyState:
        return self._project_state(self._state_payload())

    def latest_state(self) -> BodyState | None:
        """Project the newest native sample already received, without an IPC read."""
        with self._lock:
            raw = self._last_state_payload
            return self._project_state(raw) if raw is not None else None

    def get_context_state(self) -> tuple[BodyState, str]:
        """Read the trailing Agent context radar and BodyState from one IPC sample."""
        from minebot.spatial_sense import compass_heading, render_surroundings, ways_out

        try:
            raw = self._state_payload()
        except (RealClientIpcError, RealClientProtocolError, OSError):
            with self._lock:
                last = self._last_state_payload
            if last is None:
                raise
            # The last good sample, never zeros or an empty default: marked stale, it is said as old.
            return replace(self._project_state(last), stale=True), ""
        state = self._project_state(raw)
        if state.missing or state.stale:
            return state, ""
        # Snapshot replacement is atomic. Never label a map with another
        # position's blocks when an IPC push overtakes this read.
        with self._lock:
            cells = self._snapshot_cells if raw is self._last_state_payload else {}
        radar = render_surroundings(raw.get("spatial_sense"), compass_heading(raw.get("yaw")),
                                    cells=cells, origin=tuple(math.floor(v) for v in state.pos))
        # What each side holds, read from the same slices, closes the radar: the map says what is there,
        # these lines say which sides are open, water, or solid with or without liquid behind them.
        ways = ways_out(raw.get("spatial_sense"), raw.get("surface"), with_radar=True) if radar else []
        return state, "\n".join([radar, *ways]) if radar else ""

    def _project_state(self, cached: Mapping[str, Any]) -> BodyState:
        with self._lock:
            active = self._active is not None
        state = _body_state(self.bot_name, cached, pending=active)
        movement = cached.get("movement")
        if self._movement_lost:
            # Python no longer holds the setting, whatever the client still says: the legs are stopped.
            state = replace(state, movement={"mode": "stand", "lost": self._movement_lost})
        elif isinstance(movement, Mapping):
            state = replace(state, movement=dict(movement))
        if self._eyes_off_faces:
            state = replace(state, eyes_off_faces=True)
        if cached.get("leave_hurting_places", not self._stays_in_hurt) is False:
            state = replace(state, stays_in_hurting_places=True)
        if cached.get("guard_shots", self._guards_shots) is True:
            state = replace(state, guards_shots=True)
        if self._walk_look_down:
            return replace(state, walk_look_down=True)
        # False only while a death has turned the Agent's setting off.
        return replace(state, walk_look_down=False) if self._walk_gaze_reset_by_death else state

    def get_context_entities(self) -> tuple[dict[str, Any], ...]:
        """Agent-only facts from the latest state read; no additional IPC read.

        Keep these beside the public BodyState projection so reflex/Decision
        frames and tool receipts retain their existing shape.
        """
        with self._lock:
            entities = (self._last_state_payload or {}).get("entities")
            if not isinstance(entities, list):
                return ()
            return tuple(deepcopy(entity) for entity in entities if isinstance(entity, dict))

    def _snapshot(self) -> tuple[dict[str, Any], str]:
        with self._lock:
            raw = self._last_state_payload
        if raw is not None:
            return raw, "snapshot"
        return self._state_payload(), "state_read"

    def read_snapshot(self) -> tuple[BodyState, dict[str, Any]]:
        raw, source = self._snapshot()
        details = {"source": source, **sample_metadata(raw)}
        for key in ("on_ground", "in_water", "in_lava", "head_in_liquid", "on_fire"):
            if isinstance(raw.get(key), bool):
                details[key] = raw[key]
        for key in ("air_left_s", "way_up_s"):
            value = raw.get(key)
            if type(value) in (int, float) and math.isfinite(value):
                details[key] = value
        if isinstance(raw.get("last_shot"), dict):
            details["last_shot"] = deepcopy(raw["last_shot"])
        return self._project_state(raw), details

    def snapshot_inventory(self) -> dict[str, Any] | None:
        raw, source = self._snapshot()
        def whole(frame):
            return (isinstance(frame.get("inventory"), Mapping) and frame.get("inventory_complete") is not False
                    and frame.get("inventory_includes_selected") is not False)

        if source == "snapshot" and not whole(raw):
            raw, source = self._state_payload(), "state_read"
        if not whole(raw):
            return None
        return {"counts": dict(self._project_state(raw).inventory_counts or {}),
                "source": source, **sample_metadata(raw)}

    def snapshot_block(self, pos: tuple[int, int, int], *, entity_radius: int) -> PerceptionResult:
        with self._lock:
            raw = self._last_state_payload or {}
            cell = self._snapshot_cells.get(pos)
        if cell is None:
            result = self.perceive("blockAt", dict(zip("xyz", pos)))
            result.data["source"] = "world_read"
        else:
            result = PerceptionResult(bot=self.bot_name, scope="blockAt", type="perception", ok=True,
                                      complete=True, data={**deepcopy(cell), **sample_metadata(raw), "source": "snapshot"})
        if result.ok:
            here, entities = raw.get("position"), raw.get("entities")
            if not here or not isinstance(entities, list) or math.dist(here, [v + .5 for v in pos]) > entity_radius:
                result.data["entities_not_read"] = "outside the client entity snapshot"
            else:
                result.data["entities_in_cell"] = [
                    {k: deepcopy(e[k]) for k in ("type", "name", "id", "pos") if k in e}
                    for e in entities if e.get("pos") and tuple(map(math.floor, e["pos"])) == pos
                    and (e.get("health") is None or e["health"] > 0)]
                if cell is None:
                    result.data["entities_sampled_at_ms"] = raw.get("sampled_at_ms")
        return result

    def get_program_facts(self) -> dict[str, Any]:
        raw, source = self._snapshot()
        return {**self._reflex_facts(raw, True), "source": source}

    def get_reflex_facts(self, *, include_surroundings: bool = False) -> dict[str, Any]:
        """Read existing native facts before the public BodyState projection.

        Ground/contact facts belong to the reflex frame; they are not added
        to tool receipts or the public BodyState contract.
        """
        return self._reflex_facts(self._state_payload(), include_surroundings)

    def _reflex_facts(self, raw: Mapping[str, Any], include_surroundings: bool) -> dict[str, Any]:
        with self._lock:
            active = self._active is not None
        # Preserve the established pos/inventory_counts vocabulary for plan
        # bindings while exposing ground/eye facts from the SAME sample.
        projected = asdict(_body_state(self.bot_name, raw, pending=active))
        projected.pop("walk_look_down", None)  # the Agent's setting; Decision frames do not carry it
        projected.pop("eyes_off_faces", None)
        projected.pop("stays_in_hurting_places", None)
        projected.pop("guards_shots", None)
        projected.pop("movement", None)  # the raw state below carries the client's own
        # BodyState uses legacy sentinel values for missing observations.
        # Reflex facts must not turn those sentinels into observed death,
        # hunger, midnight or an origin position after leaving the world.
        for key in ("health", "food", "oxygen", "time", "dimension"):
            if key not in raw:
                projected.pop(key, None)
        if projected.get("missing"):
            projected.pop("pos", None)
        facts = {**projected, **raw}
        sense = facts.pop("spatial_sense", None)
        if include_surroundings and not projected.get("missing") and isinstance(sense, dict):
            facts["surroundings"] = sense
        return facts

    def _state_payload(self) -> dict[str, Any]:
        self._ensure_connected()
        cached = self.ipc.state()
        return self._merge_state_payload(cached, clear_missing=True)

    def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        if scope == "inventory":
            return self._inventory_perception(params)
        if scope == "container":
            return self._container_perception(params)
        if scope == "recipeData":
            return self._world_read_perception(scope, params)
        if scope == "findBlocks":
            return self._find_blocks_perception(params)
        if scope in {"blockAt", "blockCells", "blockBatch", "nearbyBlocks", "environment", "sightLines", "exposure"}:
            return self._world_read_perception(scope, params)
        if scope in {"baritoneState", "processState"}:
            try:
                state = self._state_payload()
            except Exception as error:
                return _gap_perception(self.bot_name, scope, f"state_read:{type(error).__name__}")
            return PerceptionResult(
                bot=self.bot_name,
                scope=scope,
                type="perception",
                ok=True,
                complete=True,
                data={
                    key: state[key]
                    for key in (
                        "position", "creative", "inventory", "inventory_usable", "inventory_usable_scope",
                        "inventory_cursor", "menu_cursor", "menu", "menu_id", "menu_state_id",
                        "crafting_grid_residue", "usable_melee_weapon", "inventory_slots", "inventory_complete",
                        "inventory_includes_selected", "inventory_count_scope", "selected_slot",
                        "selected_item", "selected_item_known", *SAMPLE_FIELDS, "active_action_id", "melee_target_id", "combat_progress",
                        "active_action_known", "pathing", "any_process_active", "mine_active", "goal_active",
                        "get_active", "explore_active", "follow_active", "farm_active",
                        "builder_active", "builder_paused", "elytra_active", "elytra_loaded",
                        "elytra_safe_to_cancel", "elytra_destination", "elytra_path_size",
                        "baritone_goal", "following", "allow_break", "allow_place", "scaffold_blocks",
                        "explore_for_blocks", "replant_crops", "farm_max_scan_size", "build_in_layers",
                        "get_to_block_blacklist", "builder_placeable", "builder_min_layer",
                        "builder_max_layer", "builder_selections", "path_estimated_ticks", "navigation", "allow_inventory",
                    )
                    if key in state
                },
                uncertainty=[],
            )
        if scope in {"nearbyEntities", "nearbyHostiles"}:
            return self._entity_perception(scope, params)
        if scope == "capabilities":
            return PerceptionResult(
                bot=self.bot_name,
                scope=scope,
                type="perception",
                ok=True,
                complete=True,
                data={
                    "capabilities": self.capability_manifest(),
                    "unsupported": self.unsupported_capability_manifest(),
                },
                uncertainty=[],
            )
        return _gap_perception(self.bot_name, scope)

    def read_retreat(self, radius: int) -> tuple[BodyState, PerceptionResult, dict | None, dict | None]:
        """Feet, pursuers, fall and the client's most recent exit in one sample."""
        state = self._state_payload()
        seen = self._entities_in(state, "nearbyHostiles", {"radius": radius, "limit": 16})
        fall = state.get("fall")
        escape = state.get("escape")
        return (self._project_state(state), seen, dict(fall) if isinstance(fall, dict) else None,
                dict(escape) if isinstance(escape, dict) else None)

    def _entity_perception(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        try:
            state = self._state_payload()
        except Exception as error:
            return _gap_perception(self.bot_name, scope, f"state_read:{type(error).__name__}")
        return self._entities_in(state, scope, params)

    def _entities_in(self, state: Mapping[str, Any], scope: str, params: dict[str, object]) -> PerceptionResult:
        raw_entities = state.get("entities")
        if not isinstance(raw_entities, list):
            return _gap_perception(self.bot_name, scope, "client_entity_snapshot_missing")
        limit = max(1, min(128, int(params.get("limit") or 64)))
        entities = [dict(item) for item in raw_entities if isinstance(item, Mapping)
                    and (item.get("health") is None or float(item["health"]) > 0)]
        # Filter the one native observation. The client also reports fixed
        # entities it tracks beyond the local box (e.g. on distant pillars).
        radius = max(1, float(params.get("radius") or 32))
        if scope == "nearbyHostiles":
            radius = min(radius, ENTITY_SNAPSHOT_RADIUS)
        # The nearest hit box where the Body reports one, as the frame says it:
        # the dragon within range by its parts but out of it by its centre was
        # offered to shoot and then not found.
        entities = [item for item in entities if _reach2(item) <= radius * radius]
        raw_types = params.get("types") or params.get("entity_types") or []
        if isinstance(raw_types, str):
            raw_types = [raw_types]
        types = {_unnamespace(str(value)) for value in raw_types}
        if types:
            entities = [item for item in entities if _unnamespace(str(item.get("type", ""))) in types]
        if scope == "nearbyHostiles":
            entities = [item for item in entities if bool(item.get("hostile"))]
        match = params.get("match")
        terms = match if isinstance(match, list) else [match]
        names = {term.strip() for term in terms if isinstance(term, str) and term.strip()}
        if names:
            kinds = {_unnamespace(term).casefold() for term in names}
            entities = [item for item in entities if str(item.get("id") or "") in names
                        or str(item.get("name") or "") in names
                        or _unnamespace(str(item.get("type", ""))).casefold() in kinds]
        entities.sort(key=lambda item: (_reach2(item), str(item.get("id", ""))))
        coverage = {"radius": radius, "limit": limit}
        if names:
            coverage["match"] = match
        if radius > ENTITY_SNAPSHOT_RADIUS:
            coverage["outside"] = (
                f"Beyond the {ENTITY_SNAPSHOT_RADIUS}-block box only tracked fixed entities are sampled."
            )
        return PerceptionResult(
            bot=self.bot_name,
            scope=scope,
            type="perception",
            ok=True,
            complete=len(entities) <= limit,
            data={"entities": entities[:limit], "count": min(len(entities), limit), "coverage": coverage,
                  **sample_metadata(state)},
            uncertainty=[],
        )

    def _world_read_perception(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        try:
            self._ensure_connected()
            if scope == "blockBatch" and "condition" not in params:
                params = {**params, "palette": True}
            response = self.ipc.world_read(scope, params)
        except Exception as error:
            return _gap_perception(self.bot_name, scope, f"world_read:{type(error).__name__}")
        data = response.get("data")
        if not isinstance(data, dict):
            data = {key: value for key, value in response.items() if key not in {"type", "request_id"}}
        data = {**sample_metadata(response), **data}
        if scope == "blockBatch" and "palette" in data:
            # Expand before any observer sees the sample. Programs can
            # mutate nested properties, including those of duplicate cells.
            states = data.pop("palette")
            cells = []
            try:
                for x, y, z, index in data["blocks"]:
                    if not 0 <= index < len(states):
                        raise ValueError
                    state = states[index].copy()
                    if "properties" in state:
                        state["properties"] = dict(state["properties"])
                    cells.append(dict(state, x=x, y=y, z=z))
            except (AttributeError, KeyError, TypeError, ValueError):
                return _gap_perception(self.bot_name, scope, "invalid_block_palette")
            data["blocks"] = cells
        if (self._block_observer is not None and response.get("ok", True)
                and scope in {"blockAt", "blockCells", "blockBatch", "nearbyBlocks", "findBlocks"}):
            observed = {**params, **data} if scope == "blockAt" else dict(data)
            try:
                self._block_observer({"metrics": {"scope": scope, "data": observed,
                                                   "dimension": data.get("dimension") or self.known_dimension()}})
            except Exception:
                # Ownership persistence cannot erase a received world read.
                pass
        return PerceptionResult(
            bot=self.bot_name,
            scope=scope,
            type="perception",
            ok=bool(response.get("ok", True)),
            complete=bool(response.get("complete", True)),
            data=dict(data),
            uncertainty=list(response.get("uncertainty") or []),
            error=None if response.get("ok", True) else str(response.get("error") or "world_read_failed"),
        )

    def execute(self, action: Action) -> Result:
        # A call whose stop was requested starts no further native action: its
        # thread was retired and the next call may already own the Body.
        execution_checkpoint()
        if remaining_s() <= 0:
            return _gap_result(action, self.bot_name, "deadline_exceeded")
        objective = _objective_for(action)
        wire_action = _wire_action_for(action)
        control = None if objective is not None or wire_action is not None else _control_for(action)
        if objective is None and control is None and wire_action is None:
            return _gap_result(action, self.bot_name, "unsupported_action")
        with self._lock:
            allowed_controls = {"builder_pause", "builder_resume"}
            if self._active is not None and self._active.action.name in {"getToBlock", "baritoneGetToBlock"}:
                allowed_controls.add("get_to_block_blacklist")
            if self._active is not None and (control is None or control[0] not in allowed_controls):
                return _gap_result(action, self.bot_name, "body_busy")
            if control is None and self._control_unknown:
                return _gap_result(action, self.bot_name, "control_unknown")
            pending = _PendingAction(action=action, done=threading.Event(), observation=current_tool_observation(),
                                     scope_exempt=SCOPE_EXEMPT.get())
            if control is None:
                self._active = pending
            self._pending[action.id] = pending
            self._prune_pending_locked()
        # The caller's look_down wins; else the Agent's standing walk gaze, for walks.
        look_down = control is None and current_walk_look_down(
            self._walk_look_down, walking_action=_is_walk(action))
        thread = threading.Thread(
            target=self._run_action,
            args=(pending, objective, control, wire_action, _timeout_ms(action), look_down),
            name=f"minebot-real-client-{action.id[:8]}",
            daemon=True,
        )
        thread.start()
        return Result(
            id=action.id,
            bot=self.bot_name,
            type="result",
            ok=True,
            accepted=True,
            complete=False,
            data={
                "action": action.name,
                "objective": objective,
                "wire_action": None if wire_action is None else wire_action["name"],
                "control": None if control is None else control[0],
                "provider": "baritone",
            },
        )

    def _run_action(
        self,
        pending: _PendingAction,
        objective: str | None,
        control: tuple[str, dict[str, object]] | None,
        wire_action: dict[str, object] | None,
        timeout_ms: int,
        look_down: bool = False,
    ) -> None:
        SCOPE_EXEMPT.set(pending.scope_exempt)
        try:
            self._ensure_connected()
            if control is not None:
                control_type, fields = control
                drop_slot = None
                if control_type == "primitive" and fields.get("action_name") == "dropItem":
                    before = self._state_payload()
                    drop_slot = int(dict(fields.get("params") or {}).get("slot", before.get("selected_slot", 0)))
                    count_before = next((int(slot.get("count",0)) for slot in before.get("inventory_slots",[]) if slot.get("slot")==drop_slot),0)
                response = self.ipc.control(control_type, **fields)
                if drop_slot is not None:
                    raw_before = response.get("drop_count_before")
                    raw_after = response.get("drop_count_after")
                    response["count_before"] = (
                        raw_before if isinstance(raw_before, int) and not isinstance(raw_before, bool) else count_before
                    )
                    response["count_after"] = (
                        raw_after if isinstance(raw_after, int) and not isinstance(raw_after, bool)
                        else next((int(slot.get("count", 0)) for slot in response.get("inventory_slots", []) if slot.get("slot") == drop_slot), 0)
                    )
                event = _control_event(self.bot_name, pending.action, response)
                self._merge_state_payload(response)
            elif wire_action is not None:
                wire_params = dict(wire_action.get("params") or {})
                if look_down:
                    wire_params["look_down"] = True
                terminal = self.ipc.action(
                    str(wire_action["name"]),
                    wire_params,
                    action_id=pending.action.id,
                    timeout_ms=timeout_ms,
                    on_progress=lambda payload: self._on_progress(pending, payload),
                )
                event = _terminal_event(self.bot_name, pending.action, terminal)
                self._merge_state_payload(terminal.payload)
            else:
                assert objective is not None
                extra: dict[str, Any] = {"look_down": True} if look_down else {}
                if pending.action.name in {"navigate", "moveTo", "navigateTo", "followEntity", "baritoneFollow"}:
                    navigation = {key: pending.action.params[key]
                                  for key in ("allow_swim", "aquatic_traversal", "max_water_drop_depth", "max_fall", "escape", "flight", "escape_until",
                                              "no_progress_ticks", "max_dig", "protect_blocks", "owned_blocks", "scaffold_blocks")
                                  if key in pending.action.params}
                    if navigation:
                        extra["navigation"] = navigation
                terminal = self.ipc.command(objective, action_id=pending.action.id, timeout_ms=timeout_ms,
                                            on_progress=lambda payload: self._on_progress(pending, payload),
                                            **extra)
                event = _terminal_event(self.bot_name, pending.action, terminal)
                self._merge_state_payload(terminal.payload)
        except Exception as error:
            reason = str(error) if isinstance(error, RealClientRejected) else f"transport:{type(error).__name__}"
            event = Event(
                seq=self._next_seq(),
                tick=0,
                bot=self.bot_name,
                name=_terminal_name(pending.action.name),
                data={
                    "action_id": pending.action.id,
                    "success": False,
                    "status": "failed",
                    "reason": reason,
                    "stopped_reason": reason,
                    "message": str(error),
                    "terminal_source": "native_rejection" if isinstance(error, RealClientRejected) else "python_transport",
                    "control_unknown": not isinstance(error, RealClientRejected) and control is None,
                },
            )
            if isinstance(error, RealClientNotAccepted):
                # Nothing started, so the slot is free; the same arguments are
                # refused the same way unless the refusal was about the moment.
                event.data["native_started"] = False
                event.data["retryable"] = error.reason in _TRANSIENT_REFUSALS
        if event.seq == 0:
            event = Event(
                seq=self._next_seq(),
                tick=event.tick,
                bot=event.bot,
                name=event.name,
                data=dict(event.data),
            )
        if pending.observer_errors:
            event = Event(seq=event.seq, tick=event.tick, bot=event.bot, name=event.name,
                          data={**event.data, "progress_observer_errors": pending.observer_errors})
        if control is None:
            event.data[WORLD_EDIT_RECEIPT] = _world_edit_receipt(pending, event.data)
        with self._lock:
            pending.terminal = event
            pending.done.set()
            self._event_queue.append(event)
            self.event_log.append(event)
            if len(self.event_log) > EVENT_LOG_LIMIT:
                del self.event_log[:-EVENT_LOG_LIMIT]
            if self._active is pending:
                if event.data.get("control_unknown"):
                    self._control_unknown = True
                else:
                    self._active = None
            self._prune_pending_locked()
        try:
            self._notify(pending, {"type": "terminal", **event.data})
        finally:
            # Release caller-captured supervision closures/records once terminal is delivered.
            pending.observation = None

    def _notify(self, pending: _PendingAction, payload: dict[str, Any]) -> None:
        if pending.observation is not None:
            call_id, notify = pending.observation
            try:
                notify({**payload, "action_id": pending.action.id, "call_id": call_id,
                        "received_at_monotonic": time.monotonic()})
            except Exception:
                # Observation failure cannot replace a native terminal.
                pending.observer_errors += 1

    def _on_progress(self, pending: _PendingAction, payload: dict[str, Any]) -> None:
        with self._lock:
            if self._active is not pending or payload.get("action_id") != pending.action.id:
                return
            edits = payload.get("world_edits")
            if isinstance(edits, list):
                pending.world_edits.extend(edit for edit in edits if isinstance(edit, dict))
            if not payload.get("lite"):
                # Lite frames and observer keys feed the panel only, never the state cache.
                self._merge_state_payload(
                    {key: value for key, value in payload.items() if key not in _OBSERVER_ONLY_FIELDS})
        self._notify(pending, payload)

    def sample_native_state(self) -> dict[str, Any] | None:
        """Sample the native Body while idle, once the client is ready."""
        with self._lock:
            if self._active is not None:
                return None
        if not self._ready:
            return None
        return self._state_payload()

    def stop_reported(self) -> bool:
        """Whether the action the latest interrupt asked to stop has its terminal in."""
        with self._lock:
            return self._stopping is not None and self._stopping.done.is_set()

    def confirm_control_idle(self) -> dict[str, Any]:
        """Fresh native evidence, independent of Python worker/lane occupancy.

        The action an interrupt asked to stop says itself when it stopped:
        until its native terminal is in it is stopping, and a terminal that
        says the native side stopped settles it with no state read. A state
        read waits for the client's render thread, and a stop settled about a
        tenth of a second after its terminal had come in while the next
        action waited.
        """
        with self._lock:
            stopping = self._stopping
            if stopping is not None and not stopping.done.is_set():
                return {"native_stopped": False, "control_unknown": True,
                        "active_action_id": stopping.action.id, "sampled_at_ms": None,
                        "late_native_terminal": None}
            told = stopping.terminal.data if stopping is not None and stopping.terminal is not None else {}
            if (told.get("terminal_source") == "native" and told.get("native_stopped") is True
                    and self._active is None):
                self._stopping = None
                self._control_unknown = False
                return {"native_stopped": True, "control_unknown": False, "active_action_id": None,
                        "sampled_at_ms": told.get("sampled_at_ms"), "late_native_terminal": None}
        state = self._state_payload()
        late_facts = None
        take_late = getattr(self.ipc, "take_late_terminal", None)
        with self._lock:
            candidates = [p for p in self._pending.values() if p.done.is_set() and p.terminal is not None
                          and p.terminal.data.get("terminal_source") == "python_transport"
                          and p.late_terminal is None]
        for pending in candidates if callable(take_late) else []:
            payload = take_late(pending.action.id)
            if payload is not None:
                native = RealClientTerminal(pending.action.id, str(payload.get("status")),
                                            str(payload.get("reason")), payload)
                event = _terminal_event(self.bot_name, pending.action, native)
                late_facts = {**event.data, "late_native_terminal": True, "advice_superseded": True}
                archived = Event(seq=self._next_seq(), tick=event.tick, bot=event.bot,
                                 name=event.name, data=late_facts)
                with self._lock:
                    pending.late_terminal = archived
                    self.event_log.append(archived)
                    if len(self.event_log) > EVENT_LOG_LIMIT:
                        del self.event_log[:-EVENT_LOG_LIMIT]
        stopped = (state.get("active_action_known") is True
                   and state.get("active_action_id") is None
                   and (_legs_walking(state)
                        or (state.get("any_process_active") is False
                            and state.get("pathing") is False)))
        with self._lock:
            # The native terminal of the stopped action has to be in too: the
            # next action is refused while it is still pending here.
            stopped = stopped and (self._active is None or self._active.done.is_set())
            if stopped:
                self._control_unknown = False
                if self._active is not None and self._active.done.is_set():
                    self._active = None
        return {"native_stopped": stopped, "control_unknown": not stopped,
                "active_action_id": state.get("active_action_id"),
                "sampled_at_ms": state.get("sampled_at_ms"), "late_native_terminal": late_facts}

    def _merge_state_payload(self, payload: Mapping[str, object], *, clear_missing: bool = False) -> dict[str, Any]:
        # Never splice a previous location's cells or inventory into a new sample.
        raw = dict(payload)
        cells = raw.pop("block_cells", None) or ()
        if "position" not in raw and not clear_missing:
            return raw  # A notification without a sample cannot replace the last observation.
        with self._lock:
            previous = self._last_state_payload or {}
            if (raw.get("snapshot_seq") is not None and previous.get("snapshot_seq") is not None
                    and raw["snapshot_seq"] <= previous["snapshot_seq"]):
                return dict(previous)  # a correlated reply overtaken by a push: the newer sample is the answer
            self._last_state_payload = raw if "position" in raw else None
            self._snapshot_cells = {(c["x"], c["y"], c["z"]): c for c in cells if c.get("observed") is not False}
            self.snapshot_version += 1
        return raw

    def await_action_terminal(
        self,
        action_id: str,
        timeout_s: float = 15.0,
        poll_interval_s: float = 0.10,
        terminal_events: set[str] | None = None,
        intermediate_events: set[str] | None = None,
    ) -> Event:
        del poll_interval_s, intermediate_events
        with self._lock:
            pending = self._pending.get(str(action_id))
        if pending is None:
            raise BodyActionTimeoutError(
                f"unknown real-client action: {action_id}",
                diagnostics={"action_id": action_id, "provider": "baritone"},
            )
        if not pending.done.wait(max(0.01, float(timeout_s))):
            raise BodyActionTimeoutError(
                f"real-client action timed out: {action_id}",
                diagnostics={"action_id": action_id, "provider": "baritone"},
            )
        assert pending.terminal is not None
        terminal = pending.terminal
        if terminal_events is not None and terminal.name not in terminal_events:
            raise ValueError(f"unexpected real-client terminal {terminal.name!r}")
        with self._lock:
            if (
                pending is not self._active
                and pending is not self._stopping
                and (
                    terminal.data.get("terminal_source") != "python_transport"
                    or pending.late_terminal is not None
                )
            ):
                self._pending.pop(str(action_id), None)
        # A composite can verify hundreds of cells without returning each
        # action's receipt. Publish before the next step can plan a walk.
        # Keep persistence off the IPC reader and outside the pending lock.
        receipt = terminal.data.get(WORLD_EDIT_RECEIPT)
        if self._block_observer is not None and receipt and receipt.get("edits"):
            try:
                self._block_observer({"metrics": {WORLD_EDIT_RECEIPT: receipt,
                                                  "purpose": pending.action.params.get("purpose")}})
            except Exception:
                # As for a read, the native result must survive an archive failure.
                pending.observer_errors += 1
        return terminal

    def _prune_pending_locked(self) -> None:
        if len(self._pending) <= PENDING_HISTORY_LIMIT:
            return
        for key in list(self._pending):
            if len(self._pending) <= PENDING_HISTORY_LIMIT:
                break
            entry = self._pending[key]
            if entry.done.is_set() and entry is not self._active and entry is not self._stopping:
                self._pending.pop(key, None)

    def poll_events(self) -> list[Event]:
        with self._lock:
            events = list(self._event_queue)
            self._event_queue.clear()
        return events

    def interrupt(self, reason: str | None = None) -> Result:
        with self._lock:
            pending = self._active
            self._stopping = None
        if pending is None:
            try:
                state = self._state_payload()
                if state.get("any_process_active") and not _legs_walking(state):
                    stopped = self.ipc.control("primitive", action_name="stop", params={})
                    self._merge_state_payload(stopped)
                    return Result(
                        id=None, bot=self.bot_name, type="result", ok=True, accepted=True,
                        complete=not bool(stopped.get("any_process_active")),
                        data={"native_process_stop": True, "reason": reason or "interrupt_requested"},
                    )
            except RealClientIpcError as error:
                return Result(id=None, bot=self.bot_name, type="result", ok=False, accepted=False,
                              complete=True, error=f"cancel_transport:{type(error).__name__}")
            return Result(
                id=None,
                bot=self.bot_name,
                type="result",
                ok=False,
                accepted=False,
                complete=True,
                error="no_action_active",
            )
        try:
            self.ipc.cancel(pending.action.id)
            with self._lock:
                self._stopping = pending
        except RealClientIpcError as error:
            return Result(
                id=pending.action.id,
                bot=self.bot_name,
                type="result",
                ok=False,
                accepted=False,
                complete=True,
                error=f"cancel_transport:{type(error).__name__}",
            )
        return Result(
            id=pending.action.id,
            bot=self.bot_name,
            type="result",
            ok=True,
            accepted=True,
            complete=False,
            data={"action_id": pending.action.id, "reason": reason or "interrupt_requested"},
        )

    def spawn(self, *args: object, **kwargs: object) -> Result:
        del args, kwargs
        return _gap_result(None, self.bot_name, "client_lifecycle_owned_by_launcher")

    def despawn(self) -> Result:
        return _gap_result(None, self.bot_name, "client_lifecycle_owned_by_launcher")

    def ignite_block(self, *args: object, **kwargs: object) -> Event:
        if not args:
            return _gap_event(self.bot_name, "igniteDone", "invalid_request:missing_target")
        pos = args[0]
        params: dict[str, object] = {"target": list(pos) if isinstance(pos, (list, tuple)) else pos}
        params.update(kwargs)
        return self._execute_sync_event(Action.create("igniteBlock", params), "igniteDone")

    def sow_crop(self, *args: object, **kwargs: object) -> Event:
        if not args:
            return _gap_event(self.bot_name, "sowDone", "invalid_request:missing_target")
        pos = args[0]
        params: dict[str, object] = {"target": list(pos) if isinstance(pos, (list, tuple)) else pos}
        params.update(kwargs)
        return self._execute_sync_event(Action.create("sowCrop", params), "sowDone")

    def _execute_sync_event(self, action: Action, expected_name: str) -> Event:
        accepted = self.execute(action)
        if not accepted.ok or not accepted.accepted:
            return _gap_event(self.bot_name, expected_name, accepted.error or "body_rejected")
        try:
            return self.await_action_terminal(action.id, timeout_s=_timeout_seconds(action))
        except Exception as error:
            return _gap_event(self.bot_name, expected_name, f"terminal:{type(error).__name__}")

    def close(self) -> None:
        with self._ready_lock:
            self._ready = False
        self.ipc.close()

    def _inventory_perception(self, params: dict[str, object]) -> PerceptionResult:
        try:
            state = self._state_payload()
        except Exception as error:
            return _gap_perception(self.bot_name, "inventory", f"state_read:{type(error).__name__}")
        slots = state.get("inventory_slots")
        if not isinstance(slots, list):
            return _gap_perception(self.bot_name, "inventory", "client_inventory_slots_missing")
        return self._slot_page("inventory", slots, params, metadata={
            **sample_metadata(state),
            'inventory_complete': state.get('inventory_complete'),
            **{
                key: state[key]
                for key in (
                    'inventory_cursor',
                    'menu_cursor',
                    'menu',
                    'menu_id',
                    'menu_state_id',
                    'crafting_grid_residue',
                    'inventory_usable',
                    'inventory_usable_scope',
                    'usable_melee_weapon',
                )
                if key in state
            },
        })

    def _container_perception(self, params: dict[str, object]) -> PerceptionResult:
        pos = _position(params.get("pos"))
        if pos is None:
            return _gap_perception(self.bot_name, "container", "invalid_request:pos")
        try:
            if int(params.get("start") or 0) == 0 or pos not in self._container_pages:
                self._ensure_connected()
                response = self.ipc.control("container_read", params={"pos": list(pos)})
                if not response.get("ok", False):
                    return _gap_perception(self.bot_name, "container", str(response.get("error") or "container_read_failed"))
                self._container_pages[pos] = dict(response.get("data") or {})
                self._container_pages.move_to_end(pos)
                while len(self._container_pages) > CONTAINER_PAGES_LIMIT:
                    self._container_pages.popitem(last=False)
            data = self._container_pages[pos]
            slots = data.get("slots")
            if not isinstance(slots, list):
                return _gap_perception(self.bot_name, "container", "client_container_slots_missing")
            return self._slot_page("container", slots, params, metadata=data)
        except Exception as error:
            return _gap_perception(self.bot_name, "container", f"container_read:{type(error).__name__}")

    def _slot_page(
        self, scope: str, slots: list[object], params: dict[str, object],
        *, metadata: Mapping[str, object] | None = None,
    ) -> PerceptionResult:
        start = max(0, int(params.get("start") or 0))
        limit = max(1, min(128, int(params.get("limit") or 46)))
        next_start = start + limit if start + limit < len(slots) else None
        return PerceptionResult(
            bot=self.bot_name,
            scope=scope,
            type="perception",
            ok=True,
            complete=next_start is None,
            data={
                **dict(metadata or {}),
                "start": start,
                "limit": limit,
                "nextStart": next_start,
                "totalSlots": len(slots),
                "slots": slots[start : start + limit],
            },
            uncertainty=[] if next_start is None else [{"reason": "page_limit"}],
            next=None if next_start is None else str(next_start),
        )

    def _find_blocks_perception(self, params: dict[str, object]) -> PerceptionResult:
        raw_types = params.get("block_types") or params.get("types") or params.get("block_ids")
        if isinstance(raw_types, str):
            targets = [raw_types]
        elif isinstance(raw_types, (list, tuple)):
            targets = [str(value) for value in raw_types]
        else:
            target = params.get("block") or params.get("type")
            targets = [str(target)] if target else []
        if not targets:
            return _gap_perception(self.bot_name, "findBlocks", "invalid_request:no_block_types")
        # findBlocks uses the client's correlated world-read lane, independent of the action slot.
        return self._world_read_perception("findBlocks", {**params, "block_types": targets})

    def _next_seq(self) -> int:
        with self._lock:
            self.last_seq += 1
            return self.last_seq


def _reach2(item: Mapping[str, Any]) -> float:
    nearest = item.get("nearest_dist")
    if isinstance(nearest, (int, float)) and not isinstance(nearest, bool):
        return float(nearest) ** 2
    return float(item.get("dist2", float("inf")))


def _legs_walking(state: Mapping[str, object]) -> bool:
    """The Body walks on its own keep_moving setting: that pathing is the legs, not an action.

    No action runs then, and an interrupt has nothing to stop. Reading the legs'
    pathing as a running action quarantined control and failed every reflex call
    with BodyRecoveryRequired while keep_moving was on.
    """
    movement = state.get("movement")
    return (isinstance(movement, Mapping) and movement.get("mode") == "keep_moving"
            and movement.get("held_by_action") is False)


# A client that walks its legs again by itself after an action cannot hold a committed leg setting.
LEGS_RESUME_UNASKED = "client_resumes_legs_unasked"
# Lifecycle edges after which the client no longer holds the leg setting Python committed.
# The client's scope monitor reports (body_constraints.CLIENT_EVENTS).
SCOPE_EVENTS = frozenset({"scopeStop", "scopeMissed", "scopeLanded", "scopeRoute"})
_LEGS_LOST_BY = {"death": "death", "world_disconnected": "disconnected", "movement_ended": "ended"}


def _short_id() -> str:
    import uuid
    return uuid.uuid4().hex[:12]


def _body_state(bot_name: str, payload: Mapping[str, Any], *, pending: bool) -> BodyState:
    position = payload.get("position")
    if not isinstance(position, (list, tuple)) or len(position) != 3:
        return BodyState(
            bot=bot_name,
            pos=(0.0, 0.0, 0.0),
            yaw=None,
            pitch=None,
            health=None,
            food=None,
            oxygen=None,
            inventory_raw="",
            inventory_hash="",
            effects=None,
            time=0,
            weather=None,
            dimension=None,
            complete=False,
            missing=True,
            pending_action_count=1 if pending else 0,
        )
    inventory = {
        _unnamespace(str(item)): int(count or 0)
        for item, count in dict(payload.get("inventory") or {}).items()
    }
    raw_usable = payload.get("inventory_usable")
    inventory_usable = (
        {
            _unnamespace(str(item)): int(count or 0)
            for item, count in dict(raw_usable).items()
        }
        if isinstance(raw_usable, Mapping)
        else None
    )
    raw_inv_cursor = payload.get("inventory_cursor")
    inventory_cursor = dict(raw_inv_cursor) if isinstance(raw_inv_cursor, Mapping) else None
    raw_menu_cursor = payload.get("menu_cursor")
    menu_cursor = dict(raw_menu_cursor) if isinstance(raw_menu_cursor, Mapping) else None
    raw_weapon = payload.get("usable_melee_weapon")
    usable_melee_weapon = _optional_item(raw_weapon) if raw_weapon is not None else None
    raw_inventory = json.dumps(inventory, sort_keys=True, separators=(",", ":")) if isinstance(payload.get("inventory"), Mapping) else ""
    return BodyState(
        bot=bot_name,
        pos=(float(position[0]), float(position[1]), float(position[2])),
        yaw=_optional_float(payload.get("yaw")),
        pitch=_optional_float(payload.get("pitch")),
        health=_optional_float(payload.get("health")),
        food=_optional_int(payload.get("food")),
        oxygen=_optional_int(payload.get("oxygen")),
        inventory_raw=raw_inventory,
        inventory_hash=hashlib.sha256(raw_inventory.encode()).hexdigest(),
        effects=[dict(effect) for effect in payload.get("effects", []) if isinstance(effect, Mapping)],
        time=int(payload.get("time") or 0),
        day=_optional_int(payload.get("day")),
        dark_outside=payload.get("dark_outside"),
        weather=payload.get("weather"),
        **sample_metadata(payload),
        sleeping=payload.get("sleeping"),
        # Unknown, not the overworld: a bed in the Nether explodes.
        dimension=str(payload["dimension"]) if payload.get("dimension") else None,
        complete=True,
        missing=False,
        inventory_counts=inventory if isinstance(payload.get("inventory"), Mapping) else None,
        inventory_usable=inventory_usable,
        inventory_cursor=inventory_cursor,
        menu_cursor=menu_cursor,
        usable_melee_weapon=usable_melee_weapon,
        inventory_complete=payload.get("inventory_complete") if isinstance(payload.get("inventory_complete"), bool) and isinstance(payload.get("inventory"), Mapping) else None,
        inventory_includes_selected=payload.get("inventory_includes_selected") if isinstance(payload.get("inventory_includes_selected"), bool) else None,
        selected_item_known=payload.get("selected_item_known") if isinstance(payload.get("selected_item_known"), bool) else None,
        selected_slot=_optional_int(payload.get("selected_slot")),
        selected_item=_optional_item(payload.get("selected_item")),
        last_shot=deepcopy(payload["last_shot"]) if isinstance(payload.get("last_shot"), Mapping) else None,
        offhand_item=_optional_item(payload.get("offhand_item")),
        body_owner=bot_name,
        pending_action_count=1 if pending else 0,
        hurt_source=dict(payload["hurt_source"]) if isinstance(payload.get("hurt_source"), Mapping) else None,
        armor=({str(slot): str(item or "").removeprefix("minecraft:") for slot, item in payload["armor"].items()}
               if isinstance(payload.get("armor"), Mapping) else None),
        tool_wear=([{"item": str(entry.get("item") or "").removeprefix("minecraft:"), "left": int(entry["left"]),
                     "max": int(entry["max"])} for entry in payload["tool_wear"]
                    if isinstance(entry, Mapping) and isinstance(entry.get("left"), int) and isinstance(entry.get("max"), int)]
                   if isinstance(payload.get("tool_wear"), list) else None),
        walks_at=_optional_float(payload.get("walks_at")),
        sprints_at=_optional_float(payload.get("sprints_at")),
        light=({"block": int(payload["light"]["block"]), "sky": int(payload["light"]["sky"])}
               if isinstance(payload.get("light"), Mapping)
               and all(isinstance(payload["light"].get(key), int) and not isinstance(payload["light"].get(key), bool)
                       for key in ("block", "sky")) else None),
        surface=(dict(payload["surface"]) if isinstance(payload.get("surface"), Mapping)
                 else {"sky": "unknown", "reason": "surface_fact_unavailable"}),
        head_in_liquid=payload["head_in_liquid"] if isinstance(payload.get("head_in_liquid"), bool) else None,
        water_mobility=payload["water_mobility"] if isinstance(payload.get("water_mobility"), dict) else None,
        on_fire=optional_bool(payload.get("on_fire")),
        fire_ticks=_optional_int(payload.get("fire_ticks")),
        fire_resistant=optional_bool(payload.get("fire_resistant")),
        inventory_slots_used=(bag_slots_used(payload.get("inventory_slots")) or [None])[0],
    )


def _optional_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _optional_item(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return _unnamespace(value)


def _objective_for(action: Action) -> str | None:
    params = dict(action.params)
    name = action.name
    if name == "navigate":
        goal = _goal_objective(params.get("goal"), params.get("final_reach_distance"))
        return f"walk:{goal}" if goal is not None and params.get("walk_only") is True else goal
    if name in {"moveTo", "navigateTo"}:
        if name == "moveTo" and params.get("center_in_cell"):
            return None
        target = _position(params.get("target"))
        if target is None:
            waypoints = params.get("waypoints")
            if isinstance(waypoints, (list, tuple)) and waypoints:
                target = _position(waypoints[-1])
        if target is None:
            return None
        return f"near:{target[0]}:{target[1]}:{target[2]}:{max(0, math.floor(float(params.get('arrival_radius', 1))))}"
    if name in {"mineResource", "baritoneMine"}:
        return _mine_objective(params)
    if name in {"getToBlock", "baritoneGetToBlock"}:
        return _item_objective("get", params.get("block") or params.get("target"))
    if name in {"explore", "baritoneExplore"}:
        anchor = _position(params.get("anchor") or params.get("pos"))
        return None if anchor is None else f"explore:{anchor[0]}:{anchor[2]}"
    if name in {"followEntity", "baritoneFollow"}:
        target = params.get("target_uuid") or params.get("target") or params.get("target_name") or params.get("target_type")
        if not isinstance(target, str) or not target.strip():
            return None
        keep_distance = max(0.0, float(params.get("keep_radius", 3)))
        radius = max(0, math.floor(keep_distance - 1))
        return f"follow:{target.strip()}:{radius}:{keep_distance}"
    if name in {"pickupItems", "baritonePickup"}:
        return _item_objective("pickup", params.get("item") or params.get("target"))
    if name in {"farmArea", "baritoneFarm"}:
        anchor = _position(params.get("anchor") or params.get("pos"))
        if anchor is None:
            return None
        return f"farm:{max(1, int(params.get('range') or 16))}:{anchor[0]}:{anchor[1]}:{anchor[2]}"
    if name in {"buildStructure", "baritoneBuild"}:
        anchor = _position(params.get("anchor") or params.get("origin"))
        size = params.get("size")
        if anchor is None or not isinstance(size, (list, tuple)) or len(size) != 3:
            return None
        block = params.get("block") or params.get("target")
        if not isinstance(block, str) or not block.strip():
            return None
        return f"build:{_unnamespace(block)}:{anchor[0]}:{anchor[1]}:{anchor[2]}:{int(size[0])}:{int(size[1])}:{int(size[2])}"
    if name in {"clearArea", "baritoneClear"}:
        start = _position(params.get("start") or params.get("anchor"))
        end = _position(params.get("end"))
        if start is None or end is None:
            return None
        return f"clear:{start[0]}:{start[1]}:{start[2]}:{end[0]}:{end[1]}:{end[2]}"
    if name in {"elytraTravel", "baritoneElytra"}:
        target = _position(params.get("target") or params.get("destination"))
        return None if target is None else f"elytra:{target[0]}:{target[1]}:{target[2]}"
    if name == "rangedAttack":
        return None
    return None


# Actions that walk the Body somewhere. The Agent's standing walk gaze reaches
# these when they start outside a walking tool (Decision's own moves, plan
# internals); aimed uses, fights, mining and building keep their own aim.
WALKING_ACTION_NAMES = frozenset({
    "navigate", "moveTo", "navigateTo", "getToBlock", "baritoneGetToBlock",
    "explore", "baritoneExplore", "followEntity", "baritoneFollow",
    "pickupItems", "baritonePickup", "stepTo", "keepMoving", "exploreFrontier", "returnInto",
})


def _is_walk(action: Action) -> bool:
    return action.name in WALKING_ACTION_NAMES


def _wire_action_for(action: Action) -> dict[str, object] | None:
    """Return typed actions whose execution lifecycle is owned by the client.

    This includes native schematic building: file paths travel as JSON and the
    action remains pending until the Baritone process finishes or is canceled.
    """
    if action.name == "baritoneBuilderBuildFile":
        return {"name": "builderBuildFile", "params": dict(action.params)}
    if action.name == "moveTo" and action.params.get("center_in_cell"):
        # A zero-radius path goal accepts anywhere in the block, including
        # the edge that prevented placement. Keep the requested precision.
        cell = _position(action.params.get("target"))
        if cell is None:
            return None
        return {"name": "stepTo", "params": {"target": list(cell), "center_radius": action.params["arrival_radius"]}}
    names = {
        "engageEntity", "rangedAttack", "craftItem", "containerTransfer",
        "furnaceTransfer", "handoffItem", "ascend", "digDown", "digUp", "useItem", "placeBlock", "mineBlock", "collectBlock", "collectBlocks", "builderBuildFile",
        "leaveLava", "stepTo", "cushionFall", "keepMoving", "digOut", "exploreFrontier",
        "shelterInPlace", "raiseShield", "placeBedAndSleep", "pillarUp", "fish", "swim", "returnInto",
    }
    if action.name not in names:
        return None
    params = dict(action.params)
    if not (params.get("hold_position") or params.get("stay_in_cell")) and (walk := WALK_FROM.get()) and (action.name in {"engageEntity", "rangedAttack", "raiseShield"} or
            (action.name == "useItem" and params.get("mode") == "continuous" and "look_at" not in params)):
        params["walk_from"] = walk
    if action.name == "handoffItem" and params.get("timeout_ticks") is not None:
        params.setdefault("pickup_timeout_ticks", int(params["timeout_ticks"]))
    return {"name": action.name, "params": params}


def _control_for(action: Action) -> tuple[str, dict[str, object]] | None:
    params = dict(action.params)
    name = action.name
    if name in {"baritoneSettings", "setBaritoneSettings"}:
        values = params.get("settings")
        if not isinstance(values, Mapping):
            values = {
                key: value
                for key, value in params.items()
                if key in {"explore_for_blocks", "replant_crops", "farm_max_scan_size", "build_in_layers"}
            }
        return ("settings", dict(values)) if values else None
    if name in {"builderPause", "baritoneBuilderPause"}:
        return ("builder_pause", {})
    if name in {"builderResume", "baritoneBuilderResume"}:
        return ("builder_resume", {})
    if name in {"builderOpenSchematic", "baritoneBuilderOpenSchematic"}:
        return ("builder_open_schematic", {})
    if name in {"builderOpenLitematic", "baritoneBuilderOpenLitematic"}:
        try:
            index = int(params.get("index") or 0)
        except (TypeError, ValueError):
            return None
        return ("builder_open_litematic", {"index": index})
    if name in {"exploreFilter", "baritoneExploreFilter"}:
        path = params.get("path")
        if not isinstance(path, str) or not path.strip():
            return None
        return ("explore_filter", {"path": path, "invert": bool(params.get("invert", False))})
    if name in {"elytraRepack", "baritoneElytraRepack"}:
        return ("elytra_repack", {})
    if name in {"elytraReset", "baritoneElytraReset"}:
        return ("elytra_reset", {})
    if name in {"getToBlockBlacklistClosest", "baritoneGetToBlockBlacklistClosest"}:
        return ("get_to_block_blacklist", {})
    if name in {"builderSelectionAdd", "baritoneBuilderSelectionAdd"}:
        pos1 = params.get("pos1")
        pos2 = params.get("pos2")
        if not isinstance(pos1, (list, tuple)) or not isinstance(pos2, (list, tuple)):
            return None
        return ("builder_selection", {"operation": "add", "pos1": list(pos1), "pos2": list(pos2)})
    if name in {"builderSelectionClear", "baritoneBuilderSelectionClear"}:
        return ("builder_selection", {"operation": "clear"})
    if name in {
        "builderSelectionExpand", "baritoneBuilderSelectionExpand",
        "builderSelectionContract", "baritoneBuilderSelectionContract",
        "builderSelectionShift", "baritoneBuilderSelectionShift",
    }:
        direction = params.get("direction")
        if not isinstance(direction, str) or not direction.strip():
            return None
        try:
            amount = int(params.get("amount", 1))
        except (TypeError, ValueError):
            return None
        if amount < 1 or amount > 256:
            return None
        operation = "expand" if "Expand" in name else "contract" if "Contract" in name else "shift"
        return ("builder_selection", {"operation": operation, "direction": direction, "amount": amount})
    if name in {
        "jump", "stop", "selectItem", "selectSlot", "lookAt", "attackEntity",
        "dropItem", "moveItem", "stowCursor", "recoverMenu",
        "igniteBlock", "sowCrop",
    }:
        return ("primitive", {"action_name": name, "params": params})
    return None


def _goal_objective(raw_goal: object, arrival_radius: object) -> str | None:
    if not isinstance(raw_goal, Mapping):
        return None
    kind = str(raw_goal.get("kind") or "")
    if kind == "portal":
        if not any(key in raw_goal for key in "xyz"):
            return "portal:nearest"
        pos = _position([raw_goal.get(key) for key in "xyz"])
        return f"portal:{pos[0]}:{pos[1]}:{pos[2]}" if pos is not None else None
    if kind == "xz_near":
        try:
            x, z, radius = (int(raw_goal[key]) for key in ("x", "z", "radius"))
        except (KeyError, TypeError, ValueError):
            return None
        return f"xz_near:{x}:{z}:{radius}" if radius >= 0 else None
    if kind == "near":
        pos = raw_goal.get("pos")
        if pos is None:
            pos = [raw_goal.get("x"), raw_goal.get("y"), raw_goal.get("z")]
        position = _position(pos)
        if position is None:
            return None
        radius_raw = raw_goal.get("range", raw_goal.get("radius", arrival_radius or 1))
        try:
            radius = max(0, math.floor(float(radius_raw)))
        except (TypeError, ValueError):
            return None
        return f"near:{position[0]}:{position[1]}:{position[2]}:{radius}"
    if kind == "block":
        position = _position(
            raw_goal.get("pos")
            if raw_goal.get("pos") is not None
            else [raw_goal.get("x"), raw_goal.get("y"), raw_goal.get("z")]
        )
        if position is None:
            return None
        return f"block:{position[0]}:{position[1]}:{position[2]}"
    if kind == "xz":
        try:
            return f"xz:{int(raw_goal['x'])}:{int(raw_goal['z'])}"
        except (KeyError, TypeError, ValueError):
            return None
    if kind == "y_level":
        try:
            return f"y:{int(raw_goal['y'])}"
        except (KeyError, TypeError, ValueError):
            return None
    if kind == "avoid":
        fallback = raw_goal.get("fallback")
        if fallback is not None:
            return None
        pos = _position(raw_goal.get("pos"))
        if pos is None:
            return None
        try:
            distance = max(1, int(raw_goal.get("min_distance", 1)))
        except (TypeError, ValueError):
            return None
        return f"away:{pos[0]}:{pos[1]}:{pos[2]}:{distance}"
    if kind == "composite":
        if str(raw_goal.get("mode") or "any") != "any":
            return None
        children = raw_goal.get("goals")
        if not isinstance(children, (list, tuple)) or not 1 <= len(children) <= 64:
            return None
        tokens = [_goal_token(child) for child in children]
        if any(token is None for token in tokens):
            return None
        return "any:" + "|".join(token for token in tokens if token is not None)
    return None


def _goal_token(raw_goal: object) -> str | None:
    if not isinstance(raw_goal, Mapping):
        return None
    kind = str(raw_goal.get("kind") or "")
    if kind == "xz_near":
        return _goal_objective(raw_goal, None)
    if kind == "near":
        position = _position(
            raw_goal.get("pos")
            if raw_goal.get("pos") is not None
            else [raw_goal.get("x"), raw_goal.get("y"), raw_goal.get("z")]
        )
        if position is None:
            return None
        try:
            radius = max(0, math.floor(float(raw_goal.get("range", raw_goal.get("radius", 1)))))
        except (TypeError, ValueError):
            return None
        return f"near:{position[0]}:{position[1]}:{position[2]}:{radius}"
    if kind == "xz":
        try:
            return f"xz:{int(raw_goal['x'])}:{int(raw_goal['z'])}"
        except (KeyError, TypeError, ValueError):
            return None
    if kind == "y_level":
        try:
            return f"y:{int(raw_goal['y'])}"
        except (KeyError, TypeError, ValueError):
            return None
    if kind == "block":
        position = _position(
            raw_goal.get("pos")
            if raw_goal.get("pos") is not None
            else [raw_goal.get("x"), raw_goal.get("y"), raw_goal.get("z")]
        )
        return None if position is None else f"block:{position[0]}:{position[1]}:{position[2]}"
    return None


def _mine_objective(params: Mapping[str, object]) -> str | None:
    raw_blocks = params.get("blocks")
    if isinstance(raw_blocks, str):
        blocks = [raw_blocks]
    elif isinstance(raw_blocks, (list, tuple)):
        blocks = [str(value) for value in raw_blocks]
    else:
        target = params.get("block") or params.get("target")
        blocks = [target] if isinstance(target, str) else []
    normalized = [_unnamespace(value) for value in blocks if isinstance(value, str) and value.strip()]
    if not normalized:
        return None
    item = params.get("item")
    expected = _unnamespace(item) if isinstance(item, str) and item.strip() else normalized[0]
    quantity_raw = params.get("quantity", params.get("count", 1))
    try:
        quantity = max(1, min(4096, int(quantity_raw)))
    except (TypeError, ValueError):
        return None
    if len(normalized) == 1 and quantity == 1 and expected == normalized[0]:
        return f"mine:{normalized[0]}"
    if len(normalized) == 1 and expected != normalized[0] and quantity == 1:
        return f"mine:{normalized[0]}:{expected}"
    return f"mine:{quantity}:{','.join(normalized)}:{expected}"


def _item_objective(kind: str, value: object, item: object = None) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    target = _unnamespace(value)
    if item is None:
        return f"{kind}:{target}"
    if not isinstance(item, str) or not item.strip():
        return None
    return f"{kind}:{target}:{_unnamespace(item)}"


def _position(value: object) -> tuple[int, int, int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        # The block a point lies in is its floor. int() cuts toward zero, and at
        # negative coordinates that is the next block over: go_to_bed's step
        # onto its stand, aimed at z -19.7, was sent to the block at z -19,
        # the foot of the bed, and Baritone broke the bed to stand there
        # (again and again; a bed at positive coordinates was never
        # broken).
        return tuple(math.floor(float(part)) for part in value)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


def _timeout_ms(action: Action) -> int:
    raw = action.params.get("timeout_ms")
    if raw is None and action.params.get("timeout_ticks") is not None:
        try:
            raw = int(action.params["timeout_ticks"]) * 50
        except (TypeError, ValueError):
            raw = None
    if raw is None and action.params.get("timeout_s") is not None:
        raw = float(action.params["timeout_s"]) * 1000
    if raw is not None and action.name == "handoffItem" and "timeout_ms" not in action.params:
        # Pickup timeout starts at the drop; leave time for approach/rotation
        # and for the stopped terminal to settle before the Python wait ends.
        raw = int(raw) + 4_000
    try:
        declared = max(1, int(raw or 60_000))
    except (TypeError, ValueError):
        declared = 60_000
    return max(1, int(min(300_000, declared, remaining_s() * 1000)))


def _timeout_seconds(action: Action) -> float:
    return min(_timeout_ms(action) / 1000.0 + 5.0, remaining_s() + RECEIPT_GRACE_S)


def _world_edit_receipt(pending: _PendingAction, data: Mapping[str, Any]) -> dict[str, Any]:
    """Every confirmed edit the client reported for this action, and whether that is all of them.

    Complete only when the client counted the same number of edits, did not
    hit its cell cap, had no change still waiting for the server's
    confirmation, and the action ended with a native terminal. A client
    without the count leaves completeness unknown.
    """
    expected = data.get("world_edit_count")
    truncated = data.get("world_edits_truncated")
    unconfirmed = data.get("world_edits_unconfirmed")
    unconfirmed = unconfirmed if type(unconfirmed) is int else None
    native = data.get("terminal_source") == "native"
    if not isinstance(expected, int) or isinstance(expected, bool) or not isinstance(truncated, bool):
        complete = False if not native else None
    else:
        complete = (native and not truncated and not unconfirmed
                    and expected == len(pending.world_edits))
    # A portal or interruption can end the action in a different world.
    return {"action_id": pending.action.id, "dimension": data.get("action_dimension") or data.get("dimension"),
            "edits": list(pending.world_edits), "complete": complete,
            "expected_edits": expected if isinstance(expected, int) else None,
            "truncated": truncated if isinstance(truncated, bool) else None,
            "unconfirmed_edits": unconfirmed}


def _terminal_event(bot_name: str, action: Action, terminal: RealClientTerminal) -> Event:
    payload = dict(terminal.payload)
    payload.pop("block_cells", None)
    payload.pop("spatial_sense", None)
    payload["terminal_source"] = "native"
    if action.name in {"followEntity", "baritoneFollow"}:
        payload.setdefault("arrived", terminal.completed and terminal.reason == "follow_window_completed")
    payload.setdefault("stopped_reason", terminal.reason)
    position = payload.get("position")
    if isinstance(position, (list, tuple)) and len(position) == 3:
        payload.setdefault("final_x", position[0])
        payload.setdefault("final_y", position[1])
        payload.setdefault("final_z", position[2])
    payload.update({
        "action_id": action.id,
        "success": terminal.completed,
        "status": terminal.status,
        "reason": terminal.reason,
        "objective": payload.get("objective"),
    })
    return Event(
        seq=0,
        tick=0,
        bot=bot_name,
        name=_terminal_name(action.name),
        data=payload,
    )


def _control_event(bot_name: str, action: Action, response: Mapping[str, object]) -> Event:
    data = dict(response)
    data.update({
        "action_id": action.id,
        "success": True,
        "status": "completed",
        "reason": "control_applied",
        "stopped_reason": "completed",
    })
    return Event(seq=0, tick=0, bot=bot_name, name=_terminal_name(action.name), data=data)


def _terminal_name(action_name: str) -> str:
    return {
        "navigate": "navigateDone",
        "moveTo": "moveDone",
        "navigateTo": "navigateDone",
        "mineResource": "mineDone",
        "collectBlocks": "mineDone",
        "baritoneMine": "mineDone",
        "getToBlock": "getToBlockDone",
        "baritoneGetToBlock": "getToBlockDone",
        "explore": "exploreDone",
        "baritoneExplore": "exploreDone",
        "followEntity": "followDone",
        "baritoneFollow": "followDone",
        "pickupItems": "pickupDone",
        "baritonePickup": "pickupDone",
        "farmArea": "farmDone",
        "baritoneFarm": "farmDone",
        "buildStructure": "buildDone",
        "baritoneBuild": "buildDone",
        "clearArea": "clearDone",
        "baritoneClear": "clearDone",
        "elytraTravel": "elytraDone",
        "baritoneElytra": "elytraDone",
        "baritoneSettings": "baritoneSettingsDone",
        "setBaritoneSettings": "baritoneSettingsDone",
        "builderPause": "builderPauseDone",
        "baritoneBuilderPause": "builderPauseDone",
        "builderResume": "builderResumeDone",
        "baritoneBuilderResume": "builderResumeDone",
        "builderOpenSchematic": "builderOpenSchematicDone",
        "baritoneBuilderOpenSchematic": "builderOpenSchematicDone",
        "builderOpenLitematic": "builderOpenLitematicDone",
        "baritoneBuilderOpenLitematic": "builderOpenLitematicDone",
        "exploreFilter": "exploreFilterDone",
        "baritoneExploreFilter": "exploreFilterDone",
        "elytraRepack": "elytraRepackDone",
        "baritoneElytraRepack": "elytraRepackDone",
        "elytraReset": "elytraResetDone",
        "baritoneElytraReset": "elytraResetDone",
        "getToBlockBlacklistClosest": "getToBlockBlacklistDone",
        "baritoneGetToBlockBlacklistClosest": "getToBlockBlacklistDone",
        "builderSelectionAdd": "builderSelectionDone",
        "baritoneBuilderSelectionAdd": "builderSelectionDone",
        "builderSelectionClear": "builderSelectionDone",
        "baritoneBuilderSelectionClear": "builderSelectionDone",
        "builderSelectionExpand": "builderSelectionDone",
        "baritoneBuilderSelectionExpand": "builderSelectionDone",
        "builderSelectionContract": "builderSelectionDone",
        "baritoneBuilderSelectionContract": "builderSelectionDone",
        "builderSelectionShift": "builderSelectionDone",
        "baritoneBuilderSelectionShift": "builderSelectionDone",
        "builderBuildFile": "builderFileDone",
        "baritoneBuilderBuildFile": "builderFileDone",
        "baritoneCommand": "baritoneCommandDone",
        "executeBaritoneCommand": "baritoneCommandDone",
        "jump": "jumpDone",
        "stop": "stopDone",
        "selectItem": "selectItemDone",
        "selectSlot": "selectSlotDone",
        "lookAt": "lookDone",
        "useItem": "useDone",
        "attackEntity": "attackDone",
        "dropItem": "dropDone",
        "moveItem": "moveItemDone",
        "mineBlock": "mineDone",
        "collectBlock": "mineDone",
        "placeBlock": "placeDone",
        "igniteBlock": "igniteDone",
        "sowCrop": "sowDone",
        "engageEntity": "engageDone",
        "rangedAttack": "rangedDone",
        "craftItem": "craftDone",
        "containerTransfer": "containerDone",
        "furnaceTransfer": "furnaceDone",
        "handoffItem": "handoffDone",
        "ascend": "ascendDone",
        "swim": "swimDone",
        "digDown": "digDownDone",
        "digUp": "digUpDone",
        "leaveLava": "leaveLavaDone",
        "stepTo": "stepDone",
        "keepMoving": "keepMovingDone",
        "exploreFrontier": "exploreFrontierDone",
        "cushionFall": "cushionDone",
        "digOut": "digOutDone",
        "shelterInPlace": "shelterDone",
        "raiseShield": "shieldDone",
        "placeBedAndSleep": "bedSleepDone",
        "pillarUp": "pillarUpDone",
    }.get(action_name, "actionDone")


def _gap_result(action: Action | None, bot_name: str, reason: str) -> Result:
    return Result(
        id=action.id if action is not None else None,
        bot=bot_name,
        type="result",
        ok=False,
        accepted=False,
        complete=True,
        error=f"{_CAPABILITY_GAP}:{reason}",
    )


def _gap_event(bot_name: str, name: str, reason: str) -> Event:
    return Event(seq=0, tick=0, bot=bot_name, name=name, data={"success": False, "reason": reason})


def _gap_perception(bot_name: str, scope: str, reason: str | None = None) -> PerceptionResult:
    return PerceptionResult(
        bot=bot_name,
        scope=scope,
        type="perception",
        ok=False,
        complete=True,
        error=f"{_CAPABILITY_GAP}:{reason or scope}",
        uncertainty=[{"reason": reason or "capability_unavailable"}],
    )


def _unnamespace(value: str) -> str:
    return str(value).strip().removeprefix("minecraft:")


__all__ = [
    "CAPABILITY_REGISTRY",
    "UNSUPPORTED_CAPABILITIES",
    "RealClientBody",
    "RealClientCapability",
]
