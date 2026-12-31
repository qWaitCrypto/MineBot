"""Protection's right comes from objective danger: an Agent rule or a protective answer is
protection only on facts that show danger, and a protective act is read again on the
facts of now as it goes out: calm, it is not sent and its episode settles."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from minebot.app import act_frame, reflex_question as rq
from minebot.app.body_loop import BodyLoop, holder_of
from tests.unit.test_premise_gone import ZOMBIE, _facts, _send

RULE_SEAL = {"when": "a hostile mob is near", "then": "shelter_in_place(action='seal')"}
MOB = {"id": "z1", "name": "zombie", "type": "zombie", "dist": 10.0, "pos": [10.5, 64, 0.5], "hostile": True}


def test_a_protective_answer_is_protection_only_on_danger_the_facts_show():
    # A mob that cannot reach the Body draws no fight: melee is not offered there, and an answer naming it is no choice.
    calm_frame = act_frame.frame(_facts(hostiles=[MOB]), {})
    assert "melee" not in calm_frame.request["questions"]["act"]["criteria"]
    assert act_frame.choice({"answers": {"act": {"choice": "melee"}}}, calm_frame).choice == "unknown"
    raw = {"answers": {"act": {"choice": "move_away"}}}
    reached = act_frame.choice(raw, act_frame.frame(_facts(sources=[ZOMBIE], hostiles=[MOB]), {}))
    assert reached.choice == "move_away" and holder_of(reached) == "threat"


def test_is_protective_reads_a_rule_by_the_facts_not_by_its_name():
    assert rq.is_protective("move_away") and not rq.is_protective("rule_1")
    assert not rq.is_protective("rule_1", _facts())
    assert rq.is_protective("rule_1", _facts(sources=[ZOMBIE]))
    assert rq.is_protective("rule_1", {**_facts(), "health_before": 20.0, "health": 16.0, "health_lost_ago_s": 0.5})


def test_a_protective_act_on_calm_facts_of_now_is_not_sent():
    payload, sent, traced = _send(_facts(), holder="threat")
    assert sent == [] and payload["reason"] == "premise_gone" and payload["success"] is False
    assert any(event == "premise_gone" and data["holder"] == "threat" for event, data in traced)


def test_a_protective_act_with_danger_or_facts_that_cannot_tell_is_sent():
    for facts in (_facts(sources=[ZOMBIE]), _facts(sampled_ago_s=30.0), {**_facts(), "exposure_here": None}):
        payload, sent, _ = _send(facts, holder="threat")
        assert len(sent) == 1 and payload["success"] is True


def test_an_episode_whose_act_was_not_sent_for_calm_ends_without_another_question():
    async def run():
        asked = []
        owner = SimpleNamespace(decision_client=SimpleNamespace(), direct_call_handoffs={},
                                registry=SimpleNamespace(get=lambda name: SimpleNamespace(name=name)),
                                notify_reflex_fact=lambda *_: None, trace=SimpleNamespace(emit=lambda *a, **k: None))
        loop = BodyLoop(owner)
        loop._read_idle_facts = lambda: asyncio.sleep(0, result={"health": 20.0, "food": 20})

        async def judge(*args, **kwargs):
            asked.append(kwargs.get("options"))
            return rq.FrameChoice("move_away", "p", evidence={"danger": "in_danger"})

        loop._judge_terminal_frame = judge
        record = {"call_id": "plan-1", "tool": "collect_block", "params": {}, "started_at": time.monotonic(),
                  "timeout_s": 5, "questions": 0, "supervision_context": {"intent": "logs"}}
        choice = await loop._after_default_action(
            record, ("move_away", {"danger_pos": [3, 64, 0]}),
            {"success": False, "reason": "premise_gone", "metrics": {"dispatched": False}}, "p-1",
            protective_choice="move_away", episode=True)
        assert choice == "resume" and asked == []

    asyncio.run(run())


def test_incoming_flight_supersedes_a_cached_empty_exposure_grid_at_dispatch():
    sample = _facts()
    sample["projectiles"] = [{"id": "a", "name": "Arrow", "in_ticks": 7, "health": 2}]
    payload, sent, _ = _send(sample, name="raise_shield", holder="threat")
    assert sent and payload["success"]
    payload, sent, _ = _send({**sample, "projectiles": []}, name="raise_shield", holder="threat")
    assert not sent and payload["reason"] == "premise_gone"


def test_a_measured_goal_needs_its_live_return_token_and_an_unoccupied_body():
    from minebot.app import commit_next
    runtime = SimpleNamespace(decision_client=SimpleNamespace(), direct_call_handoffs={},
        trace=SimpleNamespace(emit=lambda *a, **kw: None),
        work_records=SimpleNamespace(current=SimpleNamespace(id="work"), suspended=(), terminal=lambda _: None),
        registry=SimpleNamespace(get=lambda _: SimpleNamespace(sidecar=SimpleNamespace(inventory_count="total"))))
    loop = BodyLoop(runtime)
    loop._episode = commit_next.Episode("e", "work", "a")
    record = {"claim_id": "a", "tool": "collect_resource", "params": {"item": "iron", "count": 11}}
    context = {"is_plan": True}
    def valid(facts, **edits):
        return loop._live_program_goal({**record, **edits}, context, facts, time.monotonic())
    assert valid(_facts())
    assert not valid({})
    assert not valid({**_facts(), "stale": True})
    assert not valid(_facts(sources=[ZOMBIE]))
    assert not valid({**_facts(), "instinct": {"active": "surface"}})
    assert not valid(_facts(), claim_id="another")
    assert not valid(_facts(), started_at=time.monotonic() - 10, timeout_s=1)
    assert not valid(_facts(), return_revoked="program_deadline")
    runtime.work_records.current = None
    assert not valid(_facts())
    runtime.work_records.suspended = [SimpleNamespace(id="work")]
    assert valid(_facts())
    loop._episode.revoke("replaced")
    assert not valid(_facts())


def test_replaced_parent_no_longer_offered_between_protective_actions():
    # Program cancelled while protection is still moving near blazes.
    from minebot.app import commit_next

    async def run(replace_during_question):
        ended = SimpleNamespace(result="replaced")
        records = SimpleNamespace(current=None, suspended=[], terminal=lambda _: ended)
        if replace_during_question:
            records.suspended.append(SimpleNamespace(id="old"))
        owner = SimpleNamespace(decision_client=SimpleNamespace(), direct_call_handoffs={}, work_records=records,
                                registry=SimpleNamespace(get=lambda name: SimpleNamespace(name=name)),
                                notify_reflex_fact=lambda *_: None, trace=SimpleNamespace(emit=lambda *a, **k: None))
        loop = BodyLoop(owner)
        loop._episode = commit_next.Episode("episode", "old", "owner")
        facts = _facts(sources=[ZOMBIE])
        facts.update(program_work={"pending_intent":"check footing"}, hostiles=[MOB], on_fire=True)
        loop._read_idle_facts = lambda: asyncio.sleep(0, result=facts)
        seen = []

        async def judge(*args, **kwargs):
            seen.append(kwargs["options"])
            if records.suspended:
                assert "resume" in seen[-1]
                records.suspended.clear()
                return rq.FrameChoice("resume")
            assert "resume" not in seen[-1]
            assert "waiting program" in seen[-1]["stay"]
            assert kwargs["supervision_context"].get("idle_protection")
            assert "paused_work" not in kwargs["decision_context"]
            return rq.FrameChoice("stay")

        loop._judge_terminal_frame = judge
        record = {"call_id":"old-call", "claim_id":"owner", "tool":"explore_for", "params":{},
                  "started_at":time.monotonic(), "questions":0, "timeout_s":4,
                  "supervision_context":{"intent":"old search"}}
        answer = await loop._after_default_action(record, ("move_away", {}), {"success":True},
                                                  "protect", protective_choice="move_away", episode=True)
        assert answer == "stay" and record["return_revoked"] == "superseded"
        assert len(seen) == 1 + replace_during_question
        assert commit_next.episode_outcome(loop._episode, records) == "superseded"

    asyncio.run(run(False))
    asyncio.run(run(True))
