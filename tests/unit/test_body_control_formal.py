"""Verify the BodyControl state machine with explicit and generated transitions."""
from __future__ import annotations

from minebot.app import commit_next

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

from hypothesis import settings
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from minebot.app import reflex_question as rq
from minebot.app.body_control import ADMISSION, BodyControl
from minebot.app.body_loop import BodyLoop
from minebot.app.reflex_tools import ReflexActivity, ReflexManager
from minebot.app.work_record import InterruptionCause
from minebot.brain.progress import ProgressAuthority

ROOT = Path(__file__).resolve().parents[2]


def _load_verifier():
    spec = importlib.util.spec_from_file_location("verify_body_control_sm", ROOT / "tools/verify_body_control_sm.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_formal_state_machine_zero_counterexamples_in_fixed_mode():
    mod = _load_verifier()
    as_built = mod.check_model("as_built")
    assert as_built["total_counterexamples"] > 0
    # The Agent may reclaim the Body during its turn. The frame describes
    # that change so Decision keeps its choices.
    assert as_built["violations_by_invariant"]["I4_awake_owner_on_handoff"]["count"] >= 1
    assert as_built["violations_by_invariant"]["I5_only_decision_revokes"]["count"] >= 1

    fixed = mod.check_model("fixed")
    assert fixed["total_counterexamples"] == 0, fixed


def test_d1_yield_life_only_cancels_life_not_agent_plan():
    class DummyTrace:
        def __init__(self):
            self.events = []
        def emit(self, name, **kw):
            self.events.append((name, kw))

    runtime = SimpleNamespace(
        authority=ProgressAuthority(),
        body_control=BodyControl(),
        trace=DummyTrace(),
    )
    mgr = ReflexManager(runtime)
    plan_act = ReflexActivity(activity_id="plan-1", plan={"goal": "mine"}, holder="agent_plan", status="waiting")
    life_act = ReflexActivity(activity_id="life-1", plan={"goal": "eat"}, holder="life", status="running", project_id="food")
    mgr._activities["plan-1"] = plan_act
    mgr._activities["life-1"] = life_act

    assert mgr.yield_life("agent_call_arrived", cause=InterruptionCause.AGENT_PROGRAM_ARRIVAL, stop_body=False) is True
    assert life_act.status == "cancelled"
    assert plan_act.status == "waiting"


def test_d2_non_lifecycle_generation_invalidation_preserves_standing_plan():
    class DummyTrace:
        def emit(self, name, **kw):
            pass

    auth = ProgressAuthority()
    runtime = SimpleNamespace(authority=auth, body_control=BodyControl(auth), trace=DummyTrace())
    mgr = ReflexManager(runtime)
    plan_act = ReflexActivity(activity_id="plan-1", plan={"goal": "dig"}, holder="agent_plan", status="running")
    mgr._activities["plan-1"] = plan_act

    mgr._on_generation_invalidated("transport_error:move_to", 2)
    assert plan_act.status == "running"
    mgr._on_generation_invalidated("direct_call:blocked", 3)
    assert plan_act.status == "running"
    mgr._on_generation_invalidated("death", 4)
    assert plan_act.status == "cancelled"


def test_d4_ladder_options_stay_offered_while_the_agent_thinks():
    """The program takes no option away while the Agent thinks: what the
    Agent's turn is doing is Decision's to weigh (governance must not block
    the main line)."""
    profile = {
        "projects": [
            {"id": "mine_iron", "status": "active", "owner": "agent", "program": {"code": "mine()", "timeout_s": 60}},
            {"id": "food", "status": "active", "owner": "body", "program": {"code": "eat()", "timeout_s": 60}},
        ]
    }
    facts_thinking = {"agent_thinking": True, "life_profile": profile}

    assert "need_mine_iron" in rq.ladder_options(facts_thinking, profile, checked=False)


class BodyControlStateMachine(RuleBasedStateMachine):
    """Verify single-writer access and settlement recovery with generated BodyControl sequences."""

    def __init__(self):
        super().__init__()
        self.authority = ProgressAuthority()
        self.control = BodyControl(self.authority)
        self.last_gen = self.control.snapshot().generation
        self.seq = 0
        self.stops: list[str] = []

    @rule()
    def claim_agent(self):
        snap = self.control.snapshot()
        self.seq += 1
        cid = f"call-{self.seq}"
        if snap.stop_state in {"unknown", "stopping"} or snap.holder not in {"none", "unknown"}:
            try:
                commit_next.take(self.control, cid, holder="agent_call", role="agent_now")
            except RuntimeError:
                return
            raise AssertionError("claim succeeded while body was busy or unsettled!")
        out = commit_next.take(self.control, cid, holder="agent_call", role="agent_now")
        assert out.holder == "agent_call"
        assert out.stop_state == "running"

    @rule()
    def mark_stopping(self):
        self.stops.append(commit_next.stop(self.control).stop_id)

    @rule()
    def confirm_stopped(self):
        # A directed stop's own receipt lifts its barrier; a probe stands in only when no stop is under way.
        for stop_id in self.stops:
            self.control.stop_receipt(stop_id, True)
        self.stops.clear()
        snap = self.control.confirm_native_stopped(True)
        assert snap.holder == "none"
        assert snap.stop_state == "settled"

    @rule()
    def mark_unknown(self):
        snap = self.control.confirm_native_stopped(False)
        assert snap.holder == "unknown"
        assert snap.stop_state == "unknown"

    @rule()
    def invalidate_generation(self):
        self.authority.invalidate_generation("test_invalidation")

    @invariant()
    def single_writer_and_monotonic_generation(self):
        snap = self.control.snapshot()
        assert snap.generation >= self.last_gen
        self.last_gen = snap.generation
        if snap.live:
            assert snap.holder in {"agent_call", "agent_plan", "life", "threat"}
            assert snap.claim_id is not None
        if snap.stop_state == "settled":
            assert snap.holder == "none"
            assert snap.claim_id is None


TestBodyControlHypothesis = BodyControlStateMachine.TestCase
TestBodyControlHypothesis.settings = settings(max_examples=80, stateful_step_count=30)
