"""The Agent's own calls are steps, not needs: a call goes to the need it names
or to now, a call for now is no line of the ledger, its end is a notification that wakes nobody, and with needs
on the ledger there is no heartbeat: a turn that ends with nothing workable is told so once."""
import asyncio
import copy
import time
from types import SimpleNamespace

from minebot.app import fact_view
from minebot.app import ledger
from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app import wake_channel as wakes
from minebot.app.ladder_view import ladder_section
from minebot.app.runner import BODY_STAYS_NOTICE, AgentRuntime, _with_events
from minebot.app.session import HEARTBEAT_BASE_S, AgentSession
from minebot.brain.lifecycle import LifecycleState
from tests.unit.test_life_projects import manager_with
from tests.unit.test_reflex_tools import _until

PROGRAM = {"code": "collect_resource(item='logs', count=8)", "timeout_s": 60}
CALL = {"id": "call-1", "status": "active", "intent": "eat", "one_call": True,
        "program": {"code": "consume_item()", "timeout_s": 30}}


def _need(need_id, **extra):
    return {"id": need_id, "status": "active", "intent": f"{need_id} is done", "program": PROGRAM, **extra}


def _frame(states, **more):
    profile = {"projects": [_need("logs"), CALL]}
    view = {"position": [0, 64, 0], "inventory": {}, "life_profile": profile, "ladder_states": states, **more}
    return fact_view.with_needs(view, profile)


# -- A call is a step, not a need ------------------------------------------------------------------


def test_frozen_or_already_interrupted_calls_do_not_mask_the_end_of_real_work():
    for stale in ({"held_by_death": {"items": ["call-1"]}}, {"body_working": False}):
        working = _frame({"logs": "running", "call-1": "running"})
        ended = _frame({"logs": "stopped_by_agent", "call-1": "running"}, **stale)
        assert not ledger.steps_in_hand(ended)
        assert not ledger.programs_running(ended)
        kept = ledger.with_pace_marks(None, working, 0)
        [event] = wakes.deviations_between(kept, ended, 1)
        assert event["kind"] == wakes.NOTHING_WORKABLE
        assert wakes.deviations_between(ledger.with_pace_marks(kept, ended, 1), ended, 2) == []
        # Another live call still counts, even in a frame that carries the frozen pre-death item.
        again = _frame({"logs": "stopped_by_agent", "call-1": "running"}, body_working=True,
                       held_by_death={"items": ["old"]})
        assert ledger.steps_in_hand(again)


def test_a_held_need_cannot_be_the_only_running_work():
    frozen = _frame({"logs": "running", "call-1": "ran_once"}, held_by_death={"items": ["logs"]})
    assert not ledger.holds_work(ledger.work_held(frozen))
    assert not ledger.workable(frozen["needs"][0])


def test_an_item_made_from_one_call_is_no_line_of_the_ledger_nor_of_ladder():
    profile = {"projects": [_need("logs"), CALL]}
    needs = ledger.needs_view({"position": [0, 64, 0], "inventory": {}}, profile)
    assert [need["id"] for need in needs] == ["logs"]
    text = ladder_section({"profile": profile}, lambda item: {"state": "running"}, needs=needs, now=0.0)
    assert "logs" in text and "call-1" not in text
    # A ladder of calls alone is no ledger: the old wakes keep it.
    assert "needs" not in fact_view.with_needs({}, {"projects": [CALL]})


def test_a_call_that_runs_keeps_the_body_working_until_the_only_need_is_paused():
    running = _frame({"logs": "stopped_by_agent", "call-1": "running"})
    ended = _frame({"logs": "stopped_by_agent", "call-1": "ran_once"})
    assert [need["id"] for need in running["needs"]] == ["logs"]
    assert fact_view.body_work_state(running) == fact_view.WORKING
    assert fact_view.body_work_state(ended) == fact_view.WAITING
    kept = ledger.with_pace_marks(None, running, 0.0)
    [notice] = ledger.ledger_deviations(None, running, 0.0)
    assert notice["kind"] == "running_low"
    [row] = ledger.ledger_deviations(kept, ended, 1.0)
    assert row["kind"] == wakes.NOTHING_WORKABLE and row["need_id"] is None


# -- No heartbeat with a ledger; a turn that ends with nothing workable is told so --------------------


def _waiting_view():
    return {"needs": [{"id": "iron", "state": {"workable": False, "not_workable_because": "caged"}}]}


def _runtime(view):
    runtime = object.__new__(AgentRuntime)
    runtime.trace = SimpleNamespace(emit=lambda *a, **k: None)
    runtime.responses_kernel = None
    runtime._sdk_reflex_fact_listener = None
    runtime.agent_thinking = True
    runtime.fact_records = SimpleNamespace(latest_view=view)
    return runtime


def test_a_turn_with_nothing_workable_hears_it_once_on_a_tool_result():
    runtime = _runtime(_waiting_view())
    ctx = SimpleNamespace(context=SimpleNamespace(runtime=runtime))
    assert _with_events(ctx, {"success": True})["need_events"] == BODY_STAYS_NOTICE
    assert "need_events" not in _with_events(ctx, {"success": True})
    runtime._tell_body_stays()  # said in this turn already: not again at its end
    assert runtime.wake_channel.unread() == []


def test_a_turn_that_ends_with_nothing_workable_leaves_the_notice_in_the_log_and_wakes_nobody():
    runtime = _runtime(_waiting_view())
    runtime._body_stays_said = runtime._review_asked = False
    runtime.agent_thinking = False
    runtime._tell_body_stays()
    [row] = runtime.wake_channel.unread()
    assert (row["kind"], row["fact"]) == (wakes.BODY_STAYS, BODY_STAYS_NOTICE)
    assert runtime.wake_channel.announce() is None


def test_no_notice_when_the_agent_asked_for_a_review_or_something_is_workable():
    runtime = _runtime(_waiting_view())
    runtime.request_think_turn("the iron cage", 120)
    runtime._tell_body_stays()
    assert wakes.BODY_STAYS not in [row["kind"] for row in runtime.wake_channel.unread()]
    for view in ({"needs": [{"id": "iron", "state": {"workable": True}}]}, {"health": 20}):
        runtime = _runtime(view)
        runtime._tell_body_stays()
        assert runtime.wake_channel.unread() == []


def _session(view):
    session = object.__new__(AgentSession)
    queued = []
    session.parts = SimpleNamespace(
        runtime=SimpleNamespace(fact_records=SimpleNamespace(latest_view=view)),
        lifecycle=SimpleNamespace(state=LifecycleState.ACTIVE),
        authority=SimpleNamespace(current_generation=lambda: 0))
    session.work_queue = SimpleNamespace(enqueue=lambda *a, **k: queued.append(k))
    session.task_workspace = None
    session._goal_active = True
    session._heartbeat_streak = 0
    session._last_work_monotonic = time.monotonic() - HEARTBEAT_BASE_S - 1
    session._trace = lambda *a, **k: None
    return session, queued


def test_no_heartbeat_while_the_ledger_has_needs_and_the_old_one_without():
    for view in (_waiting_view(), {"needs": [{"id": "iron", "state": {"workable": True}}]}):
        session, queued = _session(view)
        assert session.queue_heartbeat_if_due() is False and queued == []
    session, queued = _session({"health": 20})
    assert session.queue_heartbeat_if_due() is True and len(queued) == 1


# -- F.6: Decision handing a step back wakes the Agent ---------------------------------------------------

# The test registry's one Body step stands in for the step that makes the pickaxe.
KIT = {"id": "kit", "status": "active", "intent": "a stone_pickaxe is in the inventory",
       "program": {"code": "step(1)", "timeout_s": 60}}
BODY = {"pos": [0.5, 64.0, 0.5], "dimension": "minecraft:overworld", "inventory_counts": {"cobblestone": 55, "stick": 1}}
# What the step's call returns when Decision's running frame answered call_agent: stopped, and handed off.
HANDED_OFF = {"success": False, "reason": "stopped_by_decision", "canRetry": True, "metrics": {
    "direct_call_handoff": {"facts": {"reason": "decision_call_agent", "decision": {"choice": "call_agent"}}}}}


def _handed_back(tmp_path):
    """Decision starts the need; while its step runs, Decision's frame answers call_agent and the step is stopped
    and handed off. Returns the Agent's runtime (its wake channel), the wakes it got, and the life store."""
    agent = _runtime({})
    agent.agent_thinking = False
    agent._sdk_reflex_fact_listener = lambda *a, **k: None
    woken = []
    agent.notify_reflex_fact = woken.append

    async def scenario():
        async def run_tool(tool, callback, *args, **kwargs):
            return copy.deepcopy(HANDED_OFF)

        manager, runtime, told, _ = manager_with(tmp_path, run_tool)
        runtime.last_known_body_state = BODY
        runtime.post_wake = agent.post_wake
        fact_view.FactRecords.of(runtime).latest_view = {"needs": [{"id": "kit", "state": {"workable": True}}]}
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(KIT) is not None
        assert await _until(lambda: runtime.life_store.project_results("kit"))
        await manager.close()
        assert not [fact for fact in told if fact.get("wake")]
        return runtime.life_store

    return agent, woken, asyncio.run(scenario())


def test_decision_handing_a_need_step_back_wakes_the_agent_with_decision_called_agent(tmp_path):
    agent, woken, store = _handed_back(tmp_path)
    [end] = store.project_results("kit")
    assert (end["outcome"], end["reason"]) == ("needs_agent", "decision_call_agent")
    # The need's try is in the log as the deviation, not as a step_ended notification that wakes nobody.
    [event] = agent.wake_channel.log.since(0)
    assert (event["need_id"], event["kind"]) == ("kit", wakes.DECISION_CALLED)
    assert event["fact"]["way"] == "step" and event["fact"]["outcome"] == "needs_agent"
    [wake] = woken
    assert wake["wake"] is True and wake["kinds"] == [wakes.DECISION_CALLED]


def test_a_hand_back_holds_the_item_until_the_agent_answers_or_the_bag_or_the_place_changes(tmp_path):
    """Decision stopped the need's run to call the Agent: on the same Body the item is not offered while that call
    is unanswered; once an Agent turn that took the call has ended, it is offered again on the same Body. A changed
    bag or place offers it before that."""
    agent, _woken, store = _handed_back(tmp_path)
    runtime = SimpleNamespace(decision_client=SimpleNamespace(), trace=SimpleNamespace(emit=lambda *a, **k: None),
                              notify_reflex_fact=lambda fact: None, wake_channel=agent.wake_channel)
    loop = BodyLoop(runtime)
    loop.current_life_profile = lambda: {"projects": [KIT]}
    loop._life_store = store

    def offered(position=BODY["pos"], inventory=BODY["inventory_counts"]):
        facts = loop._frame({"facts": {"position": list(position), "dimension": BODY["dimension"], "time": 1000,
                                       "health": 20.0, "food": 20, "inventory": dict(inventory)}})
        return [key for key in rq.idle_options(facts["facts"]) if key.startswith("need_")]

    assert offered() == []
    assert offered([6.5, 64.0, 0.5]) == []
    assert offered([40.5, 64.0, 0.5]) == ["need_kit"]
    assert offered(inventory={**BODY["inventory_counts"], "stick": 2}) == ["need_kit"]
    assert wakes.DECISION_CALLED in agent.take_wake_input()     # a turn takes the call
    assert offered() == []                                        # and is still deciding
    agent.wake_channel.turn_ended()                               # that turn ended: the Agent answered
    assert offered() == ["need_kit"]

def test_a_free_wait_of_the_agent_s_program_lends_the_body_so_nothing_workable_is_said():
    """The Agent's program loaded a furnace and waited with meanwhile='free'; the ladder's one item ran out and the
    Body stood two minutes while the Agent waited on that program. The free wait works nothing: nothing_workable is
    said (and ends the Agent's wait). A wait that holds the Body, or a read in flight, is still work."""
    free = {"wait": {"condition": "the furnace is done", "deadline": 100.0, "meanwhile": "free"}}
    held = {"wait": {**free["wait"], "meanwhile": "hold"}}
    running = _frame({"logs": "running", "call-1": "running"}, program_work=free)
    lent = _frame({"logs": "completed", "call-1": "running"}, program_work=free)
    assert ledger.steps_in_hand(lent) is False
    kept = ledger.with_pace_marks(None, running, 0.0)
    rows = ledger.ledger_deviations(kept, lent, 1.0)
    assert [row["kind"] for row in rows] == [wakes.NOTHING_WORKABLE]
    assert wakes.attention(wakes.NOTHING_WORKABLE) == wakes.DECIDE
    for still in (held, {**free, "read": "read_inventory"}):
        view = _frame({"logs": "completed", "call-1": "running"}, program_work=still)
        assert ledger.steps_in_hand(view) is True
        assert ledger.ledger_deviations(ledger.with_pace_marks(None, running, 0.0), view, 1.0) == []


def test_unanswered_turn_recovers_once_despite_candidate_then_waits_for_new_evidence():
    session, queued = _session({"needs": [{"id": "kit", "state": {"workable": True}}]})
    session._turn_pending = session._work_in_flight = False
    session.work_queue.pending_count = lambda: 0
    session.parts.lifecycle.state = LifecycleState.IDLE
    rt = session.parts.runtime
    rt.unanswered_streak, rt.model_replies = 1, 19
    for work in (fact_view.WORKING, fact_view.FREE_WAIT, fact_view.HELD_WAIT):
        rt.work_now = lambda: work
        assert not session.queue_heartbeat_if_due()
    rt.work_now = lambda: fact_view.WAITING
    rt._review_asked = True
    assert not session.queue_heartbeat_if_due()
    rt._review_asked = False
    assert session.queue_heartbeat_if_due()
    assert queued[0]["payload"]["fact"]["kind"] == "unanswered"
    session._turn_pending = False
    assert not session.queue_heartbeat_if_due()
    rt.model_replies += 1
    rt.unanswered_streak += 1
    assert not session.queue_heartbeat_if_due() and len(queued) == 1
