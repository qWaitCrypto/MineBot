"""Changing persistent movement takes a Body claim. The legs walk again
after a pause only on a fresh resume commit.

The setting can be kept by the client; the right to walk cannot. An install or replace is committed under the
claim of its own dispatch, never a claim some other work holds. After each pause the client asks, and only a
resume commit for the setting held now, at its policy revision, once, lets the legs walk again.
"""
import asyncio
import threading

from minebot.app import commit_next
from minebot.app.body_control import BodyControl
from minebot.app.body_program import program_functions
from minebot.app.client_body_tools import _set_movement_tool
from minebot.app.reflex_tools import ReflexManager
from minebot.game.real_client_body import LEGS_RESUME_UNASKED
from minebot.game.real_client_ipc import RealClientNotAccepted
from tests.unit.test_body_program_manager import _program_runtime
from tests.unit.test_real_client_body import MovementIpc, _real_client_registry_and_body
from tests.unit.test_reflex_tools import _until


class _Trace:
    def __init__(self):
        self.rows = []

    def emit(self, event, **fields):
        self.rows.append((event, fields))

    def of(self, event):
        return [fields for name, fields in self.rows if name == event]


async def _set_legs(tmp_path, *, ladder: bool, code='set_movement(mode="keep_moving", radius=12)'):
    """An Agent program whose one line sets the legs, on the real runtime; with ``ladder`` a ladder item
    holds the Body when it starts. Returns what the client was sent and the lease it was sent under."""
    runtime, *_ = _program_runtime(tmp_path, route="sdk")
    manager = runtime.reflex_manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    sent = []

    def native_set(fields):
        lease = runtime.body_control.snapshot()
        sent.append((dict(fields), lease.claim_id, lease.holder, lease.role))
        return {"movement": {**fields, "resume": "on_grant"}}

    runtime.body.set_movement = native_set
    runtime.registry.register(_set_movement_tool(runtime.body))
    if ladder:
        commit_next.take(runtime.body_control, "existing-ladder", holder="life")
    guards = runtime.body.guards = []
    runtime.body.set_guard_shots = lambda on, cause=None: guards.append(on)
    assert manager.agent_program(code, "set legs")["success"]
    assert await _until(lambda: sent or guards)
    assert await _until(lambda: manager._program_running is None and not manager.unfinished_programs())
    await manager.close()
    return runtime, sent


def _events(runtime, name):
    return [event[1] if isinstance(event, tuple) else event for event in runtime.trace.events
            if (event[0] if isinstance(event, tuple) else event["event"]) == name]


def test_movement_is_a_body_step_not_a_read(tmp_path):
    runtime, sent = asyncio.run(_set_legs(tmp_path, ladder=False))
    assert program_functions(runtime.registry)["set_movement"].body
    # Dispatched as a Body step under the program's own claim, with the commit the client keeps.
    fields, claim_id, _holder, role = sent[0]
    (step,) = [row for row in _events(runtime, "body_action_started") if row["tool"] == "set_movement"]
    assert step["claim_id"] == claim_id and role == "agent_now"
    (install,) = _events(runtime, commit_next.LEGS_EVENT)
    assert install["op"] == "install" and install["decision"] == "commit"
    assert install["claim_id"] == claim_id and install["generation"] == step["generation"]
    assert fields["commit"] == {"commit_id": install["commit_id"], "op": "install", "setting": install["commit_id"],
                                "scope": None, "policy_rev": commit_next.POLICY_REV}
    assert runtime.legs.current is not None and runtime.legs.current.setting == install["commit_id"]


def test_setting_cannot_borrow_existing_ladder_claim(tmp_path):
    runtime, sent = asyncio.run(_set_legs(tmp_path, ladder=True))
    fields, claim_id, holder, role = sent[0]
    assert claim_id != "existing-ladder" and (holder, role) == ("agent_plan", "agent_now")
    (install,) = _events(runtime, commit_next.LEGS_EVENT)
    assert install["claim_id"] == claim_id and fields["commit"]["setting"] == install["commit_id"]


def test_setting_needs_a_commit():
    """Called outside an admitted dispatch, the tool refuses and the client is sent nothing."""
    ipc = MovementIpc()
    registry, _body = _real_client_registry_and_body(ipc)
    refused = registry.get("set_movement").callable({"mode": "keep_moving"})
    assert not refused.success and refused.reason == "movement_uncommitted"
    assert not [action for action in ipc.actions if action[0] == "setMovement"]


class _LegsIpc(MovementIpc):
    """A client that holds leg grants: it records resume commits and refuses those its legs cannot take."""

    def __init__(self, refuse=None):
        super().__init__()
        self.refuse = refuse
        self.answered = threading.Event()

    def action(self, name, params, *, action_id, timeout_ms, on_progress=None):
        if name != "resumeLegs":
            return super().action(name, params, action_id=action_id, timeout_ms=timeout_ms)
        self.actions.append((name, dict(params), action_id, timeout_ms))
        self.answered.set()
        if self.refuse:
            raise RealClientNotAccepted(f"legs_resume_refused:{self.refuse}")
        return super().action("setGaze", {}, action_id=action_id, timeout_ms=timeout_ms)


def _client(refuse=None):
    ipc = _LegsIpc(refuse)
    registry, body = _real_client_registry_and_body(ipc)
    trace = _Trace()
    legs = body.leg_authority = commit_next.Legs(trace)
    tool = registry.get("set_movement")

    def set_legs(mode):
        with commit_next.leg_scope(legs.commit(mode, "program-claim", 7)):
            return tool.callable({"mode": mode})

    def ask(setting, pause):
        ipc.answered.clear()
        threads = set(threading.enumerate())
        body._on_lifecycle_event({"name": "legs_resume_wanted", "epoch": "e", "seq": 0,
                                  "data": {"setting": setting, "pause": pause, "policy_rev": commit_next.POLICY_REV}})
        for thread in set(threading.enumerate()) - threads:
            thread.join(2)

    return ipc, body, trace, legs, set_legs, ask


def _resumes(ipc):
    return [params for name, params, *_ in ipc.actions if name == "resumeLegs"]


def test_a_pause_resumes_once_on_a_matching_commit():
    ipc, _body, trace, legs, set_legs, ask = _client()
    assert set_legs("keep_moving").success
    setting = legs.current.setting
    ask(setting, 1)
    (grant,) = _resumes(ipc)
    assert grant["setting"] == setting and grant["pause"] == 1 and grant["op"] == "resume"
    assert grant["commit_id"] != setting and grant["scope"] is None and grant["policy_rev"] == commit_next.POLICY_REV
    # The same ask again is a replay: one pause, one resume.
    ask(setting, 1)
    assert len(_resumes(ipc)) == 1
    assert [(row["decision"], row["reason"]) for row in trace.of(commit_next.LEGS_EVENT) if row["op"] == "resume"] == [
        ("resume", None), ("deny", "replayed")]
    assert trace.of("legs_grant") == [{"commit_id": grant["commit_id"], "setting": setting, "pause": 1,
                                       "resumed": True, "refused": None}]


def test_old_leg_resume_cannot_restart_after_stand():
    ipc, _body, trace, legs, set_legs, ask = _client()
    set_legs("keep_moving")
    old = legs.current.setting
    set_legs("stand")
    assert legs.current.op == "replace" and legs.current.mode == "stand"
    ask(old, 1)
    assert not _resumes(ipc)
    assert trace.of(commit_next.LEGS_EVENT)[-1]["reason"] == "old_setting"
    # Nor after a new keep_moving: the old setting's pause stays paused, the new one asks for itself.
    set_legs("keep_moving")
    ask(old, 1)
    assert not _resumes(ipc)


def test_a_disconnect_or_death_leaves_the_legs_paused():
    for edge, lost in (("world_disconnected", "disconnected"), ("death", "death"), ("movement_ended", "ended")):
        ipc, body, trace, legs, set_legs, ask = _client()
        set_legs("keep_moving")
        setting = legs.current.setting
        body._on_lifecycle_event({"name": edge, "epoch": "e", "seq": 1, "data": {}})
        ask(setting, 1)
        assert not _resumes(ipc), edge
        assert trace.of(commit_next.LEGS_EVENT)[-1]["reason"] == lost


def test_a_policy_revision_other_than_the_bound_one_is_refused():
    legs = commit_next.Legs(_Trace())
    setting = legs.commit("keep_moving", "claim", 1).setting
    assert legs.ask({"setting": setting, "pause": 1, "policy_rev": commit_next.POLICY_REV + 1}) is None
    assert legs.trace.of(commit_next.LEGS_EVENT)[-1]["reason"] == "policy_changed"


def test_a_grant_the_client_refuses_is_traced_and_the_legs_stay_paused():
    ipc, _body, trace, legs, set_legs, ask = _client(refuse="old_pause")
    set_legs("keep_moving")
    ask(legs.current.setting, 1)
    assert len(_resumes(ipc)) == 1
    (answer,) = trace.of("legs_grant")
    assert answer["resumed"] is False and answer["refused"] == "legs_resume_refused:old_pause"


def test_a_client_that_resumes_unasked_is_stood_and_refused():
    """An old client says nothing of grants: it would walk again by itself after every action."""
    class OldClient(MovementIpc):
        def action(self, name, params, *, action_id, timeout_ms, on_progress=None):
            terminal = super().action(name, params, action_id=action_id, timeout_ms=timeout_ms)
            if name == "setMovement" and params["mode"] == "keep_moving":
                self.movement.pop("resume")
                terminal.payload["movement"].pop("resume")
            return terminal

    ipc = OldClient()
    registry, body = _real_client_registry_and_body(ipc)
    legs = body.leg_authority = commit_next.Legs(_Trace())
    with commit_next.leg_scope(legs.commit("keep_moving", "program-claim", 7)):
        refused = registry.get("set_movement").callable({"mode": "keep_moving"})
    assert not refused.success and refused.reason == LEGS_RESUME_UNASKED
    assert ipc.actions[-1][:2] == ("setMovement", {"mode": "stand"})
    assert legs.current is None and legs.lost == LEGS_RESUME_UNASKED


def test_reads_stay_reads():
    """A pure read in a program claims nothing and writes no leg commit."""
    decision = commit_next.decide(commit_next.CommitInput(
        "runner.run_tool", 0.0, claim=commit_next.Claim("agent_call", "c", tool="observe", mutating=False),
        facts=(("at", "run_tool"),)))
    assert decision == commit_next.Decision("read")


def test_an_instinct_switch_is_a_setting_not_a_body_write(tmp_path):
    """set_movement without a mode only switches an instinct: it claims nothing and stops no running work."""
    runtime, sent = asyncio.run(_set_legs(tmp_path, ladder=True, code="set_movement(guard_shots=True)"))
    assert runtime.body.guards == [True] and not sent
    # The ladder that held the Body still holds it; the setting took no step, no claim and no leg commit.
    assert runtime.body_control.snapshot().claim_id == "existing-ladder"
    assert not [row for row in _events(runtime, "body_action_started") if row["tool"] == "set_movement"]
    assert [(row["op"], row["claim_id"]) for row in _events(runtime, "body_control")] == [("claim", "existing-ladder")]
    assert not _events(runtime, commit_next.LEGS_EVENT)


def test_only_a_call_with_a_mode_writes_the_body():
    assert commit_next.writes_body("set_movement", True, {"mode": "stand"})
    assert not commit_next.writes_body("set_movement", True, {"guard_shots": True, "cushion_falls": False})
    assert commit_next.writes_body("move_to", True, {}) and not commit_next.writes_body("observe", False, {})


def test_shot_guard_reaches_the_client_while_another_action_has_the_writer():
    """Protection starts a retreat while the Agent switches its shot guard on."""
    from minebot.brain.progress import ProgressAuthority
    from minebot.brain.registry import WeldContext, execute_tool

    ipc = MovementIpc()
    registry, body = _real_client_registry_and_body(ipc)
    ctx = WeldContext(body, ProgressAuthority(), "stay alive")
    generation = ctx.authority.next_generation()
    assert ctx.writer.try_acquire("move_away", generation=generation)
    tool = registry.get("set_movement")
    on = execute_tool(tool, {"guard_shots": True}, ctx)
    assert on["success"] and body.guards_shots
    assert ipc.actions[-1][:2] == ("setInstincts", {"guard_shots": True})
    legs = execute_tool(tool, {"mode": "stand", "guard_shots": False}, ctx)
    assert legs["reason"] == "owner_busy" and body.guards_shots and len(ipc.actions) == 1
    assert ctx.writer.holder == "move_away" and ctx.authority.generation_current(generation)
    ctx.writer.release("move_away", generation=generation)
    assert execute_tool(tool, {"guard_shots": False}, ctx)["success"]
    assert ctx.authority.generation_current(generation) and not body.guards_shots


def test_an_instinct_switch_can_run_beside_a_program_while_a_leg_mode_must_wait(tmp_path):
    async def scenario():
        gate = threading.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, route="sdk", gates={1: gate})
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        guards = []
        runtime.body.set_guard_shots = lambda on, cause: guards.append(on)
        runtime.body.set_movement = lambda fields: {"movement": fields}
        runtime.registry.register(_set_movement_tool(runtime.body))
        try:
            assert manager.agent_program("step(1)", "walk")["success"]
            assert await _until(lambda: runtime.weld_context.writer.holder == "step")
            claim = runtime.body_control.snapshot().claim_id
            answer = manager.agent_program("set_movement(guard_shots=True)", "guard incoming shots")
            assert answer["reason"] == "started"
            assert await _until(lambda: guards == [True])
            assert runtime.body_control.snapshot().claim_id == claim
            assert runtime.weld_context.writer.holder == "step"
            assert not [a for a in _events(runtime, "body_action_started") if a["tool"] == "set_movement"]
            legs = manager.agent_program("set_movement('stand')", "stand after walking")
            assert legs["reason"] == "queued"
            assert not _events(runtime, commit_next.LEGS_EVENT)
            gate.set()
            assert await _until(lambda: _events(runtime, commit_next.LEGS_EVENT))
            assert await _until(lambda: not manager.unfinished_programs())
            assert [x["tool"] for x in calls] == ["step", "set_movement", "set_movement"]
        finally:
            gate.set()
            await manager.close()
    asyncio.run(scenario())


def test_unconfirmed_guard_is_reported_to_the_agent_without_claiming_the_body(tmp_path):
    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())

        def unavailable(on, cause):
            raise RuntimeError("no setting receipt")

        runtime.body.set_guard_shots = unavailable
        runtime.registry.register(_set_movement_tool(runtime.body))
        receipt = manager.agent_program("set_movement(guard_shots=True)", "guard shots", answer_inline=True)
        reply = await asyncio.wait_for(manager.program_answer(receipt), 2)
        assert not reply["success"] and reply["metrics"]["goal_reason"] == "instinct_setting_unconfirmed"
        assert not _events(runtime, "body_action_started")
        await manager.close()

    asyncio.run(scenario())


def _held_legs():
    control, trace = BodyControl(), _Trace()
    protection = []
    legs = commit_next.Legs(trace, control, protection=lambda: protection[-1] if protection else None)
    setting = legs.commit("keep_moving", "program-claim", 1).setting
    return control, trace, legs, setting, protection


def _ask(setting, pause):
    return {"setting": setting, "pause": pause, "policy_rev": commit_next.POLICY_REV}


def _resume_rows(trace):
    return [(row["decision"], row["reason"], row["via"]) for row in trace.of(commit_next.LEGS_EVENT)
            if row["op"] == "resume"]


def test_a_resume_under_another_lease_waits_and_is_granted_when_the_body_is_free():
    control, trace, legs, setting, _ = _held_legs()
    commit_next.take(control, "ladder", holder="life")
    assert legs.ask(_ask(setting, 1)) is None
    denied = trace.of(commit_next.LEGS_EVENT)[-1]
    assert (denied["reason"], denied["lease"]) == ("body_held", "ladder")
    # Still held: a lease change that leaves the ladder holding decides nothing.
    commit_next.take(control, "ladder", holder="life")
    assert legs.lease_changed() is None
    control.settle(claim_id="ladder")
    asked = legs.lease_changed()
    assert asked == _ask(setting, 1) and legs.lease_changed() is None
    grant = legs.ask(asked, via="lease_changed")
    assert grant is not None and (grant.setting, grant.pause) == (setting, 1)
    # Granted once for the pause, whoever asks again.
    assert legs.ask(_ask(setting, 1)) is None
    assert _resume_rows(trace) == [("deny", "body_held", "client"), ("resume", None, "lease_changed"),
                                   ("deny", "replayed", "client")]


def test_the_claim_that_set_the_legs_may_resume_them():
    control, _trace, legs, setting, _ = _held_legs()
    commit_next.take(control, "program-claim", holder="agent_plan")
    assert legs.ask(_ask(setting, 1)) is not None


def test_protection_or_a_pending_stop_holds_the_legs():
    control, trace, legs, setting, protection = _held_legs()
    protection.append(((), {"choice": "flee"}))
    assert legs.ask(_ask(setting, 1)) is None and trace.of(commit_next.LEGS_EVENT)[-1]["reason"] == "body_held"
    assert legs.lease_changed() is None
    protection.append(None)
    commit_next.take(control, "program-claim", holder="agent_plan")
    stopped = commit_next.stop(control, "program-claim")
    assert legs.ask(_ask(setting, 2)) is None and trace.of(commit_next.LEGS_EVENT)[-1]["reason"] == "body_held"
    control.settle(claim_id="program-claim")
    # The claim's release is no stop receipt: the legs stay held until the stop's own receipt.
    assert legs.lease_changed() is None
    control.stop_receipt(stopped.stop_id, True)
    # One pending ask, the latest pause.
    assert legs.lease_changed() == _ask(setting, 2)


def test_a_lost_or_replaced_setting_drops_the_pending_ask():
    for end in ("lose", "replace"):
        control, _trace, legs, setting, _ = _held_legs()
        commit_next.take(control, "ladder", holder="life")
        legs.ask(_ask(setting, 1))
        legs.lose("death") if end == "lose" else legs.commit("stand", "other", 2)
        control.settle(claim_id="ladder")
        assert legs.lease_changed() is None, end


def test_the_runtime_decides_a_held_ask_again_when_the_lease_changes(tmp_path):
    """The lease-change path (BodyControl's listener) re-decides the pending ask and sends the grant."""
    runtime, *_ = _program_runtime(tmp_path, route="sdk")
    answered = []
    done = threading.Event()

    def answer(asked, *, via):
        answered.append((runtime.legs.ask(asked, via=via), via))
        done.set()

    runtime.body.answer_legs = answer
    setting = runtime.legs.commit("keep_moving", "program-claim", 1).setting
    commit_next.take(runtime.body_control, "ladder", holder="life")
    assert runtime.legs.ask(_ask(setting, 1)) is None
    runtime.body_control.settle(claim_id="ladder")
    assert done.wait(2)
    ((grant, via),) = answered
    assert grant is not None and grant.pause == 1 and via == "lease_changed"
    rows = [(row["decision"], row["reason"], row["lease"]) for row in _events(runtime, commit_next.LEGS_EVENT)
            if row["op"] == "resume"]
    assert rows == [("deny", "body_held", "ladder"), ("resume", None, None)]


def test_persona_says_setting_the_legs_is_a_body_step():
    from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT
    assert "Setting legs or eyes does not stop the work that is running." not in MINEBOT_SYSTEM_PROMPT
    assert "Setting the leg mode is an action: like any action it waits until you are free or takes you over, so it stops other work" in MINEBOT_SYSTEM_PROMPT
    assert "Eyes and the instinct switches are settings and stop nothing." in MINEBOT_SYSTEM_PROMPT


def test_a_lost_setting_is_said_stopped_and_a_disconnected_client_is_stood_when_back():
    from types import SimpleNamespace
    from minebot.brain.context_compiler import _render_body_state

    ipc, body, _trace, legs, set_legs, _ask_client = _client()
    set_legs("keep_moving")
    assert body.get_state().movement["mode"] == "keep_moving"
    body._on_lifecycle_event({"name": "world_disconnected", "epoch": "e", "seq": 1, "data": {}})
    assert legs.current is None
    state = body.get_state()
    assert state.movement == {"mode": "stand", "lost": "disconnected"}
    line = _render_body_state(SimpleNamespace(body_state=state))
    assert "Movement: stopped (a disconnect ended your keep_moving setting)" in line and "keeps moving" not in line
    sent = len(ipc.actions)
    threads = set(threading.enumerate())
    body._on_lifecycle_event({"name": "world_ready", "epoch": "e", "seq": 2, "data": {}})
    for thread in set(threading.enumerate()) - threads:
        thread.join(2)
    assert ipc.actions[sent:] and ipc.actions[-1][:2] == ("setMovement", {"mode": "stand"})
    # Only once, and a new setting clears what STATE says.
    body._on_lifecycle_event({"name": "world_ready", "epoch": "e", "seq": 3, "data": {}})
    assert len([a for a in ipc.actions[sent:] if a[0] == "setMovement"]) == 1
    set_legs("keep_moving")
    assert body.get_state().movement["mode"] == "keep_moving"


def test_a_client_that_would_walk_unasked_is_said_stopped():
    from types import SimpleNamespace
    from minebot.brain.context_compiler import _render_body_state

    ipc, body, *_ = _client()
    body.leg_authority.commit("keep_moving", "c", 1)
    body._legs_lost(LEGS_RESUME_UNASKED)
    line = _render_body_state(SimpleNamespace(body_state=body.get_state()))
    assert "Movement: stopped (the client would walk again without asking" in line


def test_a_held_ask_is_decided_again_when_protection_ends():
    """E's last lease may end before E does: the ask held while protection ran is decided again at E's
    end, with no further lease change needed."""
    from tests.unit.test_body_arbiter import _OrphanBody, _runtime

    async def go():
        runtime = _runtime(_OrphanBody())
        loop = runtime.body_loop
        finish = asyncio.Event()
        task = loop._transaction(finish.wait(), "move_away", protective=True)
        loop._result_protections.add(task)
        loop._protection_doing = {"choice": "move_away", "tool": "move_away"}
        answered = []
        done = threading.Event()

        def answer(asked, *, via):
            answered.append((runtime.legs.ask(asked, via=via), via))
            done.set()

        runtime.body.answer_legs = answer
        try:
            setting = runtime.legs.commit("keep_moving", "installer", 1).setting
            rescue = commit_next.take(runtime.body_control, "rescue", holder="threat")
            assert runtime.legs.ask(_ask(setting, 1)) is None
            runtime.body_control.settle(claim_id=rescue.claim_id)
            await asyncio.sleep(0)
            assert not done.is_set()
            finish.set()
            await task
            assert await asyncio.to_thread(done.wait, 2)
            ((grant, via),) = answered
            assert grant is not None and grant.pause == 1
        finally:
            finish.set()
            await task
            runtime.close()

    asyncio.run(go())
