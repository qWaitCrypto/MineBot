"""Each protection episode remembers actions that had no initial effect.

Lack of effect is evidence for the next choice. Only a blocked first step precludes a move.
Report persistent harm once per cause. The interrupted call's deadline cancels
its return target. The protection episode (E) continues to assess danger and
blocks ordinary claims, including between rounds of judging the result.
"""
import asyncio

from minebot.app import commit_next
from minebot.app import reflex_question as rq
from minebot.app import wake_channel
from minebot.app.body_control import await_admission
from minebot.app.decision_client import DecisionAnswer
from tests.unit.test_result_protection_boundaries import (FACTS, GUARD_S, ORIGINAL_DEADLINE_S, Harness,
                                                           _assert_unknown)

ZOMBIE = {"id": "z1", "type": "minecraft:zombie", "name": "Zombie", "hostile": True, "dist": 2,
          "pos": [12, 64, 10]}
STUCK = {"position": [10.5, 64, 10.5], "health": 14, "food": 20, "oxygen": 300, "selected_item": "iron_sword",
         "inventory": {"oak_log": 4}, "nearby_entities": [ZOMBIE]}
HURT = {**STUCK, "health_before": 16, "health_lost_ago_s": 0.5}
EDGE = {"from": [10, 64, 10], "to": [10, 65, 11], "movement": "MovementAscend", "blocked": "cobweb"}
SIDE = {"from": [10, 64, 10], "to": [9, 64, 10], "movement": "MovementTraverse"}
EVIDENCE = {"episode": True, "harmed": True}

# The acts the frame's options bind. engage and rule_1 are one act (the nearest hostile is the zombie the rule names);
# each move_away is bound to another escape cell, the way four runs from one cobweb were.
ACTS = {
    "engage": ("engage_entity", {"target": "z1", "disengage_health": 0}),
    "rule_1": ("engage_entity", {"target": "zombie"}),
    "move_away": ("move_away", {"from_hostiles": True, "escape_target": [20, 64, 10]}),
    "rule_2": ("move_away", {"from_hostiles": True, "sprint": True}),
}
OPTIONS = {"engage": "fight it", "rule_1": "the Agent said: hit the zombie", "move_away": "run",
           "call_agent": "ask the Agent"}


def _loop():
    """A real BodyLoop whose acts end as the case says: run_tool returns the act's result and leaves the Body as
    the case's after-facts."""
    h = Harness()
    loop, ended = h.loop, []
    notes = []
    h.runtime.post_wake = notes.append

    async def run_tool(tool, *_args, **kwargs):
        result, after = ended.pop(0)
        loop._latest_facts = dict(after)
        return result

    h.runtime.run_tool = run_tool
    loop._default_action = lambda choice, execution, target=None: (
        ACTS[choice] if choice != "move_away" else
        ("move_away", {"from_hostiles": True, "escape_target": (execution.get("facts") or {}).get("to", [20, 64, 10])})
    ) if choice in ACTS else None
    return h, loop, ended, notes


async def _act(loop, ended, choice, before, result, after):
    """One protective act inside the open E, chosen on before, ending with result and the Body as after."""
    loop._latest_facts = dict(before)
    ended.append((result, after))
    answer = rq.FrameChoice(choice, "p", bound_act=ACTS[choice], evidence=EVIDENCE)
    return await loop._execute_protection(answer, call_id=f"act-{choice}")


def _rows(h, name):
    return [facts for event, facts in h.events if event == name]


def _in_episode(loop, body):
    """Run body inside one protection episode, as a protection entry (_transaction) runs it."""
    async def run():
        task = loop._transaction(body(), "move_away", protective=True)
        return await asyncio.wait_for(task, GUARD_S)
    return run


NO_HIT = {"success": False, "reason": "target_unreachable", "metrics": {"attacks": 0}}
STALLED = {"success": False, "reason": "timeout", "metrics": {}}


def test_no_effect_memory_survives_alias_and_switch():
    """An earlier miss survives a method switch without removing a valid target."""
    h, loop, ended, _notes = _loop()

    async def body():
        await _act(loop, ended, "engage", STUCK, NO_HIT, STUCK)
        await _act(loop, ended, "move_away", STUCK, STALLED, STUCK)
        offered = loop._without_failed_repeat(STUCK, dict(OPTIONS), frame="result")
        moved = {**STUCK, "position": [14.5, 64, 10.5]}
        again = loop._without_failed_repeat(moved, dict(OPTIONS), frame="result")
        return offered, again

    offered, again = asyncio.run(_in_episode(loop, body)())
    assert offered == again == OPTIONS
    assert not _rows(h, "result_option_withheld")
    # One episode across the switch: begun and ended once, its acts traced with their keys.
    phases = [row["phase"] for row in _rows(h, "protection_episode")]
    assert phases == ["begin", "end"]
    assert [row["choice"] for row in _rows(h, "protection_no_effect")] == ["engage", "move_away"]


def test_new_viable_first_step_always_offered():
    """No count closes protection's options: after five useless acts, a move_away whose first step is a new one is
    offered. One that would take the same proven-blocked first edge is not, whatever shell binds it."""
    h, loop, ended, _notes = _loop()
    stuck = {**STUCK, "escape": {"to": [20, 64, 10], "ticks": 40, "budget_ticks": 100, "first_step": EDGE}}
    side = {**stuck, "escape": {**stuck["escape"], "first_step": SIDE}}

    async def body():
        for _ in range(5):
            await _act(loop, ended, "move_away", stuck, STALLED, stuck)
        await _act(loop, ended, "engage", stuck, NO_HIT, stuck)
        blocked = loop._without_failed_repeat(stuck, {"move_away": "run", "rule_2": "sprint away"}, frame="result")
        fresh = loop._without_failed_repeat(side, {"move_away": "run", "rule_2": "sprint away"}, frame="result")
        return blocked, fresh

    blocked, fresh = asyncio.run(_in_episode(loop, body)())
    assert blocked == {}                     # rule_2 is another shell on the same blocked edge
    assert set(fresh) == {"move_away", "rule_2"}
    remembered = _rows(h, "protection_no_effect")
    # Five runs on one edge are one act remembered once; the fight has no first-step fact and says so.
    assert [row["choice"] for row in remembered] == ["move_away", "engage"]
    assert remembered[0]["key"]["first_step"]["movement"] == "MovementAscend"
    assert remembered[1]["key"]["first_step"] == commit_next.FIRST_STEP_UNKNOWN
    # Without the client's fact the first step is said unknown, never guessed.
    assert commit_next.ActKey("move_away", (), None, None, None).first_step == commit_next.FIRST_STEP_UNKNOWN


def test_no_usable_rescue_while_hurt_escalates_once():
    """Still being harmed and nothing left to offer: E puts persistent ineffective protection to the Agent once for
    its cause, however often the question is asked. Nothing stops: the option to call the Agent stays, protection
    keeps asking. With a protective act left, nothing is escalated."""
    h, loop, ended, notes = _loop()

    async def body():
        await _act(loop, ended, "engage", HURT, NO_HIT, HURT)
        partly = loop._without_failed_repeat(HURT, {"engage": "fight", "move_away": "run"}, frame="result")
        await _act(loop, ended, "move_away", HURT, STALLED, HURT)
        asked = [loop._without_failed_repeat(HURT, dict(OPTIONS), frame=frame)
                 for frame in ("result", "running", "result", "idle")]
        return partly, asked

    partly, asked = asyncio.run(_in_episode(loop, body)())
    assert partly == {"engage": "fight", "move_away": "run"}
    assert all(options == OPTIONS for options in asked)
    escalated = _rows(h, "protection_escalated")
    assert len(escalated) == 1 and escalated[0]["cause"] == "health_falling"
    told = [note for note in notes if note["kind"] == wake_channel.PERSISTENT_INEFFECTIVE_PROTECTION]
    assert len(told) == 1 and "still harmed" in told[0]["fact"]
    assert wake_channel.attention(wake_channel.PERSISTENT_INEFFECTIVE_PROTECTION) == wake_channel.DECIDE


def test_program_deadline_revokes_return_not_live_rescue():
    """The call's deadline passes while its result protection acts: the call goes back unjudged, E's return is
    revoked, and the rescue acts on under E until the danger is over; E settles with no return target."""
    async def run():
        h = Harness()
        job = h.start(ORIGINAL_DEADLINE_S)
        try:
            await h.wait_entered()
            # The harness has no work records: E's token is given the work it took the Body from by hand.
            h.loop._episode.return_to = "rid-collect"
            outcome = await asyncio.wait_for(asyncio.shield(job), GUARD_S)
            _assert_unknown(outcome, h)
            acting = h.runtime.body_control.snapshot().holder
            rows = h.episode_rows()
            assert acting == "threat" and not h.cancelled.is_set()
            assert [row["phase"] for row in rows] == ["begin", "return_revoked"]
            assert rows[1]["why"] == "program_deadline"
            await h.rescue_ends()
            await h.assert_clean()
            end = h.episode_rows()[-1]
            assert end["phase"] == "end" and end["outcome"] == "no_target" and end["revoked"] == "program_deadline"
        finally:
            await h.cleanup(job)
    asyncio.run(run())


def test_program_deadline_in_a_running_frame_rescue_returns_the_step_and_keeps_the_rescue(monkeypatch, tmp_path):
    """The program's step is stopped for protection's move_away (a running frame, p) and its own deadline passes
    while the move still runs in danger: the step goes back at its deadline, E's return is revoked, the move is not
    cut and runs to its end; E then ends calm with no target, and the stopped step is not resumed."""
    import time

    import minebot.app.direct_call_supervision as supervision_module
    from minebot.app.life_profile import LifeStore
    from minebot.app.reflex_tools import ReflexManager
    from minebot.app.runtime_state import RuntimeScope
    from minebot.brain.registry import RegisteredTool, ToolSidecar
    from minebot.contract import ToolResult
    from minebot.contract.execution import current_tool_observation, execution_checkpoint
    from tests.unit.frame_answers import answering
    from tests.unit.test_direct_call_supervision import ResetGenericCallIpc, make_runtime
    from tests.unit.test_reflex_tools import _until

    monkeypatch.setattr(supervision_module, "FAST_COMPLETION_GRACE_S", 0)
    monkeypatch.setattr(supervision_module, "FACT_FRAME_INTERVAL_S", .01)
    zombie = {"id": "zombie", "type": "minecraft:zombie", "hostile": True, "name": "Zombie", "dist": 1.0,
              "pos": [1.5, 64.0, .5], "melee_contact": True}
    danger = {"position": [.5, 64.0, .5], "health": 14, "health_before": 20, "hurt_source": {"id": "zombie"},
              "entities": [zombie]}
    calm = {"position": [.5, 64.0, .5], "health": 20, "entities": []}
    seen = {"now": danger}

    def running(facts, until):
        _call_id, notify = current_tool_observation()
        deadline = time.monotonic() + until
        while time.monotonic() < deadline:
            notify({**facts, "pathing": True, "navigation": {"pathing": True, "path_position": 0},
                    "moved": time.monotonic()})
            time.sleep(.02)
            execution_checkpoint()
        return ToolResult(True, "done", False)

    def move_away(_params):
        result = running(danger, 1.5)
        seen["now"] = calm
        return result

    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False), route="sdk")
        runtime.life_store = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot"))
        loop = runtime.body_loop
        runtime.notify_reflex_fact = lambda _fact: None
        steps = []

        async def read_now(**_kwargs):
            return dict(seen["now"])

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs["purpose"] == "result_frame":
                return "next_step"
            if kwargs["purpose"] == "default_result_frame":
                return "resume"
            if kwargs["purpose"] != "running_frame":
                return "unknown"
            return "move_away" if tool.name == "long_work" else "keep_going"

        async def can_take(*_args, **_kwargs):
            return False

        def work(_params):
            steps.append(time.monotonic())
            return running(danger, .6)

        loop._read_idle_facts, loop.judge, loop._cannot_take = read_now, answering(judge), can_take
        loop._default_action = lambda choice, _execution, _target=None: {"move_away": ("move_away", {})}.get(choice)
        loop._protection_frame_due = lambda _record, _execution: True
        runtime.registry.register(RegisteredTool(
            "long_work", "Work for a while.", {"type": "object", "additionalProperties": True}, work,
            ToolSidecar("long_work", True, source="test", body_scope=("moveTo",), timeout_s=.8),
            supervision_explanation="Work until the declared result is reached."))
        runtime.registry.register(RegisteredTool(
            "move_away", "move_away", {"type": "object", "additionalProperties": True}, move_away,
            ToolSidecar("move_away", True, source="test", body_scope=("moveTo",), timeout_s=5)))
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.agent_program("r = long_work()\nreport(ok=r.ok)", "the stone is mined",
                                         tool_call_id="mine")["success"]
            assert await _until(lambda: manager._program_running is None and loop._episode is None
                                and seen["now"] is calm, steps=800)
            return runtime, steps
        finally:
            await manager.close()
            await runtime.aclose()

    runtime, steps = asyncio.run(run())
    rows = [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in runtime.trace.events]
    names = [row["event"] for row in rows]
    episodes = [row for row in rows if row["event"] == "protection_episode"]
    assert [row["phase"] for row in episodes] == ["begin", "return_revoked", "end"]
    assert episodes[-1]["outcome"] == "no_target"
    deadline = next(i for i, row in enumerate(rows) if row["event"] == "call_supervision_default_deadline")
    assert rows[deadline]["rescue_goes_on"] is True
    stopped = [i for i, row in enumerate(rows) if row["event"] == "protection_action_stopped"]
    # The step went back while the move still ran; the move ended by itself, once.
    assert len(stopped) == 1 and deadline < stopped[0] and rows[stopped[0]]["reason"] != "cancelled"
    assert len(steps) == 1
    inside = rows[names.index("protection_episode"):len(rows) - names[::-1].index("protection_episode")]
    assert not [row for row in inside if row["event"] == "body_control" and row.get("op") == "claim"
                and row.get("holder") != "threat"]


def test_ordinary_claim_refused_between_result_rounds():
    """The result question is asked again after its protective act ended: no transaction runs, but E is still open,
    so an ordinary claim is refused at the commit point and an ordinary newcomer waits. Once the result
    question lets E go, the episode ends."""
    async def run():
        h = Harness()
        seen = {}

        async def ask(request, **kwargs):
            if h.requests[-1] == "result_frame" and h.protections and "refused" not in seen:
                try:
                    commit_next.take(h.runtime.body_control, "ordinary", holder="agent_call",
                                     episode=h.loop.protection_episode)
                except commit_next.CommitRefused as refused:
                    seen["refused"] = refused.reason
                else:
                    seen["refused"] = None
                waiting = asyncio.ensure_future(await_admission(
                    "agent_now", "ordinary", h.runtime.body_control, running_protection=h.loop.protection_episode))
                done, _ = await asyncio.wait({waiting}, timeout=.3)
                seen["admitted"] = bool(done)
                waiting.cancel()
                await asyncio.gather(waiting, return_exceptions=True)
                seen["open"] = h.loop._episode is not None and not h.loop._result_protections
                return DecisionAnswer("unknown", None, 0, len(h.requests))
            return await h.answer(request, **kwargs)

        h.runtime.decision_client.ask = ask
        h.release.set()
        job = h.start(10)
        try:
            await asyncio.wait_for(asyncio.shield(job), GUARD_S)
            assert seen == {"refused": "episode_open", "admitted": False, "open": True}
            assert [row["phase"] for row in h.episode_rows()] == ["begin", "end"]
            await h.assert_clean()
        finally:
            await h.cleanup(job)
    asyncio.run(run())


def test_result_rescue_past_program_deadline_keeps_judging_in_its_episode():
    """The call's deadline passes while its result protection acts. The act ends with the Body still hurt: E does
    not end with it, it judges the danger again and acts again in the same E (one begin, one token), until calm."""
    async def run():
        h = Harness()
        job = h.start(ORIGINAL_DEADLINE_S)
        try:
            await h.wait_entered()
            episode = h.loop._episode
            episode.return_to = "rid-collect"
            _assert_unknown(await asyncio.wait_for(asyncio.shield(job), GUARD_S), h)
            # The first act made progress (a cell left) but the Body is still being hurt: it is on fire.
            h.facts = {**FACTS, "position": [12, 64, 10], "on_fire": True}
            h.runtime.last_known_body_state = dict(h.facts)
            h.entered.clear()
            first, h.release = h.release, asyncio.Event()
            first.set()
            await asyncio.wait_for(h.entered.wait(), GUARD_S)
            assert h.loop._episode is episode and episode.outcome is None
            assert len(h.protections) == 2 and h.protections[-1].holder == "threat"
            acts = _rows(h, "protection_act")
            assert len(acts) == 2 and {row["episode_id"] for row in acts} == {episode.episode_id}
            await h.rescue_ends()
            await h.assert_clean()
            rows = h.episode_rows()
            assert [row["phase"] for row in rows] == ["begin", "return_revoked", "end"]
            assert rows[-1]["outcome"] == "no_target"
        finally:
            await h.cleanup(job)
    asyncio.run(run())


def test_escalates_when_hurt_and_no_protective_option_even_if_nothing_was_withheld():
    """Escalation follows the Body, not the question's filtering: in E, still hurt, a question with no protective
    option escalates once per cause, though nothing in it was withheld and E remembers nothing. Unhurt, or with a
    viable protective option, nothing escalates; no option is ever cut for it."""
    h, loop, _ended, notes = _loop()
    only_agent = {"call_agent": "ask the Agent"}

    async def body():
        calm_hit = loop._without_failed_repeat(STUCK, dict(only_agent), frame="result")
        viable = loop._without_failed_repeat(HURT, {"engage": "fight", **only_agent}, frame="result")
        stuck = [loop._without_failed_repeat(HURT, dict(only_agent), frame="result"),
                 loop._without_no_effect(HURT, dict(only_agent), frame="running")]
        return calm_hit, viable, stuck

    calm_hit, viable, stuck = asyncio.run(_in_episode(loop, body)())
    assert calm_hit == only_agent and viable == {"engage": "fight", **only_agent}
    assert stuck == [only_agent, only_agent]
    escalated = _rows(h, "protection_escalated")
    assert len(escalated) == 1 and escalated[0]["withheld"] == []
    assert len([note for note in notes if note["kind"] == wake_channel.PERSISTENT_INEFFECTIVE_PROTECTION]) == 1


def test_missing_effect_is_visible_and_does_not_suppress_an_attack():
    from minebot.app import act_frame

    h, loop, ended, _notes = _loop()
    async def body():
        facts = dict(STUCK)
        await _act(loop, ended, "engage", facts, NO_HIT, facts)
        options = loop._without_failed_repeat(facts, dict(OPTIONS), frame="result")
        assert set(options) == set(OPTIONS)
        from dataclasses import replace
        frame = loop._idle_frame(facts, options)
        assert "melee" in frame.request["state"]["previous_attempts"]
        assert act_frame.choice(None, frame) == rq.UNKNOWN
        fallback = rq.FrameChoice("engage", "p", bound_act=ACTS["engage"], evidence=EVIDENCE)
        assert (await loop._execute_protection(fallback))[1]["started"] is False
        picked = act_frame.choice({"answers": {"act": {"choice": "melee"}}}, frame)
        assert picked.retry_of == "act-engage"
        picked = replace(picked, bound_act=ACTS["engage"], evidence=EVIDENCE)
        ended.append((NO_HIT, facts))
        await loop._execute_protection(picked, call_id="retry")
        # An old queued answer cannot be used again after another ineffective attempt.
        assert (await loop._execute_protection(picked))[1]["started"] is False
    asyncio.run(_in_episode(loop, body)())
    assert [row["retry_of"] for row in _rows(h, "protection_act")] == [None, "act-engage"]
    assert len(_rows(h, "protection_retry_unconfirmed")) == 2


def test_act_key_documents_the_first_step_s04_reports():
    """The client's first-step fact is matched by field name and shape: the plan's first_step mapping, compared whole."""
    doc = commit_next.ActKey.__doc__
    assert "first_step" in doc and "escape" in doc and "shelter" in doc and '"movement"' in doc


def _k_row(event, line, **fields):
    return {"event": event, "_line": line, **fields}


def test_k_flags_a_no_effect_act_offered_again_and_a_second_escalation():
    from tools.check_trace_invariants import check_protection

    engage = commit_next.ActKey("engage_entity", frozenset({"z1"}), (10, 64, 10), 3, "iron_sword").payload()
    moved = {**engage, "cell": [14, 64, 10]}
    on_edge = commit_next.ActKey("move_away", (("sprint", True),), (10, 64, 10), 3, "iron_sword", EDGE).payload()
    other_shell = {**on_edge, "tool": "__reflex_step", "target": [["pos", [10, 65, 11]]]}
    rows = [
        _k_row("protection_act", 1, episode_id="E1", choice="engage", key=engage),
        _k_row("protection_no_effect", 2, episode_id="E1", choice="engage", key=engage),
        _k_row("protection_act", 3, episode_id="E1", choice="engage", key=moved),          # its cell changed
        _k_row("protection_act", 4, episode_id="E1", choice="rule_1", key=engage),         # an alias, unchanged
        _k_row("protection_act", 5, episode_id="E2", choice="engage", key=engage),         # another episode
        _k_row("protection_no_effect", 6, episode_id="E1", choice="move_away", key=on_edge),
        _k_row("protection_act", 7, episode_id="E1", choice="step_north", key=other_shell),  # same blocked edge
        _k_row("protection_act", 8, choice="engage"),
        _k_row("protection_escalated", 9, episode_id="E1", cause="health_falling"),
        _k_row("protection_escalated", 10, episode_id="E1", cause="hit:Zombie"),
        _k_row("protection_escalated", 11, episode_id="E1", cause="health_falling"),
    ]
    report = check_protection(rows)
    verdicts = [(r["assertion"], r["verdict"], r["line"], r["cause_line"]) for r in report["results"]]
    assert verdicts == [
        ("I8_no_effect_withheld", "pass", 1, None), ("I8_no_effect_withheld", "pass", 3, None),
        ("I8_no_effect_withheld", "violation", 4, 2), ("I8_no_effect_withheld", "pass", 5, None),
        ("I8_no_effect_withheld", "violation", 7, 6), ("I8_no_effect_withheld", "unknown", 8, None),
        ("I8_escalate_once", "pass", 9, None), ("I8_escalate_once", "pass", 10, None),
        ("I8_escalate_once", "violation", 11, 9)]
    assert report["violations"] == 3


def test_k_passes_the_episodes_this_code_traces():
    """A protection episode offers no failed action twice and escalates only once."""
    from tools.check_trace_invariants import check_protection

    h, loop, ended, _notes = _loop()

    async def body():
        await _act(loop, ended, "engage", HURT, NO_HIT, HURT)
        await _act(loop, ended, "move_away", HURT, STALLED, HURT)
        for _ in range(3):
            loop._without_failed_repeat(HURT, dict(OPTIONS), frame="result")
        moved = {**HURT, "position": [14.5, 64, 10.5]}
        await _act(loop, ended, "engage", moved, NO_HIT, moved)

    asyncio.run(_in_episode(loop, body)())
    rows = [{"event": event, **facts} for event, facts in h.events]
    report = check_protection(rows)
    assert report["violations"] == 0
    assert report["counts"]["I8_no_effect_withheld"] == {"pass": 3}
    assert report["counts"]["I8_escalate_once"] == {"pass": 1}


def _calm_after_a_hit_before_the_act_ended(tmp_path, monkeypatch):
    """The Body was hit just before protection's act ended, and nothing hurts it after: E's result question, then the
    idle frames that follow. Returns E's end, the trace rows and the idle questions asked."""
    import time

    from minebot.app import body_loop as body_loop_module
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _program_runtime
    from tests.unit.test_c03 import _answer, _body_tool
    from tests.unit.test_reflex_tools import _until

    monkeypatch.setattr(body_loop_module, "FLOOR_DEFAULT", ())
    monkeypatch.setattr(body_loop_module, "FACT_FRAME_INTERVAL_S", 0.05)
    hit_at = time.monotonic()

    def facts():
        ago = time.monotonic() - hit_at
        return {"position": [0, 64, 0], "pos": [0, 64, 0], "health": 16.0, "health_before": 20.0,
                "health_lost_ago_s": ago, "food": 14, "food_item": "bread", "inventory": {"bread": 3}, "entities": [], "dimension": "minecraft:overworld",
                "inventory_complete": True, "sampled_at_ms": time.time() * 1000}

    class Reads:
        timeout_s, unreachable = 2, False

        def __init__(self):
            self.asked = []

        async def ask(self, payload, **_kwargs):
            questions = payload.get("questions") or {}
            self.asked.append(sorted(questions))
            return _answer(questions, ("in_danger", "eat"))

        async def close(self):
            return None

    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        loop.attach_life_store(runtime.life_store)
        runtime.body.get_reflex_facts = facts
        _body_tool(runtime, "consume_item", [])

        async def read(*_args, **_kwargs):
            return facts()

        async def unknown(*_args, **_kwargs):
            return rq.UNKNOWN

        loop._read_idle_facts = read
        loop._judge_frame = unknown
        record = {"call_id": "protection", "tool": "step", "params": {"x": 0}, "timeout_s": None,
                  "questions": 0, "supervision_context": {"idle_protection": True}}
        loop._protection_doing = {"choice": "engage", "tool": "step"}
        await asyncio.sleep(0.05)  # the hit landed before the act ended
        work = loop._after_default_action(record, ("step", {"x": 0}), {"success": True}, "p",
                                          protective_choice="engage", episode=True)
        ended = await asyncio.wait_for(loop._transaction(work, "engage", protective=True), 2)
        decision = loop._client = runtime.decision_client = Reads()
        await loop.start()
        try:
            loop.frame_now()
            assert await _until(lambda: len(decision.asked) >= 2, steps=200)
        finally:
            await loop.stop()
            await manager.close()
            runtime.close()
        return runtime, ended, decision.asked

    runtime, ended, asked = asyncio.run(scenario())
    rows = [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in runtime.trace.events]
    return ended, rows, asked


def test_an_episode_that_ended_on_calm_is_not_reopened_by_the_harm_it_already_judged(tmp_path, monkeypatch):
    """On fresh facts after the act E finds the Body calm (rq.calm since the act ended: the loss is the act's own
    story) and ends. The idle frame that follows judges danger with E's calm, so the loss E already judged does not
    put it in danger again and no new E opens."""
    ended, rows, asked = _calm_after_a_hit_before_the_act_ended(tmp_path, monkeypatch)
    assert ended == "resume"
    assert [row["phase"] for row in rows if row["event"] == "protection_episode"] == ["begin", "end"]
    assert all("d" not in questions for questions in asked)


def test_an_episode_that_ends_on_calm_does_not_escalate_on_the_harm_it_judged(tmp_path, monkeypatch):
    """Escalation reads harm as calm does when harm continues with no effective option: a loss from before the act
    ended is the act's own story, so the round that finds the Body calm and ends E puts nothing to the Agent."""
    ended, rows, _asked = _calm_after_a_hit_before_the_act_ended(tmp_path, monkeypatch)
    assert ended == "resume"
    assert [row for row in rows if row["event"] == "protection_escalated"] == []
