from minebot.app.standing_orders import StandingOrderBook
from minebot.app.life_profile import _rules


def test_session_order_visibility_fire_and_evaluation_are_versioned_and_traceable():
    now = [10.0]
    events = []
    book = StandingOrderBook(lambda name, **payload: events.append((name, payload)), now=lambda: now[0])
    rule = {"id": "shield", "when": "an arrow is close", "then": "raise shield",
            "version": 2, "valid_for": "session", "reason": "arrow timing",
            "where": {"health": {"at_most": 10}}}
    book.sync([rule])
    assert book.visible({"health": 8})[0]["version"] == 2
    assert book.visible({"health": 8})[0]["reason"] == "arrow timing"
    assert book.active({}) == []  # UNKNOWN is not an executable predicate
    assert book.active({"health": 12}) == []
    assert book.active({"health": 8})
    assert book.fire("shield", facts={"health": 8})["id"] == "shield"
    assert any(name == "standing_order_fired" for name, _ in events)
    book.evaluate({"health": 8})
    before = len([1 for name, _ in events if name == "standing_order_evaluated"])
    book.evaluate({"health": 8})
    assert len([1 for name, _ in events if name == "standing_order_evaluated"]) == before


def test_for_and_until_expire_and_uncertain_where_is_not_executable():
    now = [0.0]
    events = []
    book = StandingOrderBook(lambda name, **payload: events.append((name, payload)), now=lambda: now[0])
    book.sync([{"id": "short", "when": "x", "then": "step", "for_s": 1,
                "where": {"health": {"at_most": 10}}}])
    assert len(book.active({"health": 8})) == 1
    assert book.active({}) == []
    now[0] = 1.1
    assert book.active({"health": 8}) == []
    book.sync([{"id": "until", "when": "x", "then": "step", "until": {"health": {"at_most": 10}},
                "where": {"health": {"at_most": 20}}}])
    assert len(book.active({"health": 15})) == 1
    assert book.active({"health": 8}) == []
    assert {payload["reason"] for name, payload in events if name == "standing_order_expired"} >= {"for_s", "until"}


def test_encounter_order_disappears_at_encounter_end():
    book = StandingOrderBook()
    book.sync([{"id": "retreat", "when": "near", "then": "step", "valid_for": "encounter",
                "where": {"health": {"at_most": 10}}}], encounter_id="e1")
    assert book.active({"health": 8}, encounter_id="e1")
    assert book.active({"health": 8}, encounter_id="e2") == []
    book.encounter_ended("e1")
    assert book.active({"health": 8}, encounter_id="e1") == []


def test_rule_profile_keeps_lifecycle_metadata():
    rules = _rules([{"id": "guard", "when": "an arrow is close", "then": "raise shield",
                     "version": 3, "valid_for": "encounter", "for_s": 2,
                     "until": {"health": {"at_most": 4}}, "reason": "shield timing",
                     "where": {"health": {"at_most": 10}}}])
    assert rules[0]["version"] == 3
    assert rules[0]["valid_for"] == "encounter"
    assert rules[0]["for_s"] == 2.0
    assert rules[0]["reason"] == "shield timing"


def test_changed_order_advances_version_when_author_omits_it():
    book = StandingOrderBook()
    book.sync([{"id": "same", "when": "x", "then": "a", "where": {"health": {"at_most": 10}}}])
    book.sync([{"id": "same", "when": "y", "then": "b", "where": {"health": {"at_most": 10}}}])
    assert book.visible({"health": 5})[0]["version"] == 2


def test_unscoped_old_rules_are_not_promoted_by_reason_or_id():
    from minebot.app.body_loop import BodyLoop
    assert "valid_for" not in _rules([{"id": "old", "when": "x", "then": "y", "reason": "legacy"}])[0]


def test_ordinary_rules_remain_available_beside_standing_rules():
    from minebot.app.reflex_question import own_rules
    ordinary = {"when": "ordinary", "then": "ordinary action", "where": {"health": {"at_most": 10}}}
    standing = {"id": "order", "valid_for": "session", "when": "order", "then": "order action",
                "where": {"health": {"at_most": 10}}}
    facts = {"item_rules": [ordinary, standing], "standing_order_rules": [standing]}
    assert ordinary in own_rules(facts)
    assert standing in own_rules(facts)


def test_agent_context_tail_shows_in_force_rules_even_when_where_is_false():
    book = StandingOrderBook()
    book.sync([{"id": "shield", "when": "arrow in 3 ticks", "then": "raise_shield()",
                "reason": "keep the measured direction", "valid_for": "session",
                "where": {"health": {"at_most": 2}}}])
    tail = book.context_tail({"health": 20})
    assert "shield v1 [session; fired 0]" in tail
    assert "arrow in 3 ticks -> raise_shield()" in tail


def test_agent_context_tail_has_a_strict_character_limit():
    book = StandingOrderBook()
    book.sync([{"id": f"rule_{i}", "when": "x" * 300, "then": "y" * 300,
                "reason": "z" * 300, "valid_for": "session", "where": {"health": 1}}
                for i in range(8)])
    tail = book.context_tail({"health": 20}, char_limit=240)
    assert len(tail) <= 240
    assert tail.endswith("[standing orders truncated]")


def test_fast_watcher_wakes_on_a_holding_order_without_waiting_for_a_decision_frame():
    import asyncio
    import time
    from types import SimpleNamespace

    from minebot.app.body_loop import BodyLoop

    async def scenario():
        events = []
        body = SimpleNamespace(get_reflex_facts=lambda: {
            "health": 4, "food": 20, "pos": [1, 64, 2], "dimension": "minecraft:overworld",
        })

        async def read(fn):
            return fn()

        runtime = SimpleNamespace(
            trace=SimpleNamespace(emit=lambda name, **payload: events.append((name, payload))),
            body=body, _read_lane=SimpleNamespace(run=read), decision_client=SimpleNamespace(),
            direct_call_handoffs={},
        )
        loop = BodyLoop(runtime)
        loop.standing_orders.sync([{
            "id": "fast", "when": "low measured health", "call": {"tool": "hold_position"},
            "valid_for": "session", "where": {"health": {"at_most": 4}},
        }])
        loop._lifecycle_started = True
        started = time.monotonic()
        watch = asyncio.create_task(loop._watch_standing_orders())
        try:
            await asyncio.wait_for(loop._loop_wakeup.wait(), 0.2)
            assert time.monotonic() - started < 0.2
            assert loop._standing_order_wake_pending
            assert loop._standing_order_fast_facts["standing_order_rules"][0]["id"] == "fast"
        finally:
            loop._lifecycle_started = False
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)

    asyncio.run(scenario())


def test_standing_order_evaluation_traces_only_verdict_transitions():
    events = []
    book = StandingOrderBook(lambda name, **payload: events.append((name, payload)))
    book.sync([{"id": "order", "when": "x", "then": "y", "valid_for": "session",
                "where": {"health": {"at_most": 10}}}])
    book.evaluate({"health": 15})
    book.evaluate({"health": 15})
    assert len([1 for name, _ in events if name == "standing_order_evaluated"]) == 1


def test_identical_reading_after_clear_can_fire_again():
    book = StandingOrderBook()
    book.sync([{"id": "watch", "valid_for": "session", "where": {"projectiles": "any"}}])
    seen = {"projectiles": [{"name": "arrow", "in_ticks": 4}]}
    assert book.evaluate(seen)
    assert book.fire("watch", facts=seen)
    assert not book.evaluate(seen)
    assert not book.evaluate({"projectiles": []})
    assert book.evaluate(seen)[0]["fired"] == 1
