"""An ordinary engagement searches its assigned area again within a fixed budget.

It reads again until the search budget is spent, binding only the target asked for inside the area asked for; an
empty end says what was searched and is not one to retry from the same place. Protection never waits on it.
"""
from minebot.body import combat
from minebot.body.combat import CombatTransactions
from minebot.game.real_client_ipc import SCOPE_EXEMPT
from tests.unit.test_engage_runtime import TARGET_UUID, FakeBody

OTHER_UUID = "22222222-2222-4222-8222-222222222222"


def cow(uuid=TARGET_UUID, dist=5.0):
    return {"id": uuid, "type": "minecraft:cow", "name": "Cow", "pos": [dist, 64.0, 0.0], "health": 10.0,
            "dist2": dist * dist}


class SeenBody(FakeBody):
    """Each read sees the next list of creatures; the last one stays."""

    def __init__(self, *reads):
        super().__init__()
        self.reads, self.count = list(reads), 0

    def perceive(self, scope, params):
        from minebot.contract import PerceptionResult
        self.count += 1
        entities = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                data={"count": len(entities), "entities": entities}, uncertainty=[])


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def engage(body, target="cow", **kwargs):
    clock = Clock()
    runtime = CombatTransactions(body, settle=clock.sleep, clock=clock)
    return runtime.engage_entity(target, timeout_s=60, **kwargs), clock


def test_missing_target_search_has_a_budget():
    # Nothing in sight: reads again until the budget is spent, then ends saying what it searched.
    body = SeenBody([])
    result, clock = engage(body)
    assert (result.success, result.reason, result.can_retry) == (False, "target_not_found", False)
    assert clock.now <= combat.SEARCH_S + 0.25
    assert result.metrics["searched"]["reads"] == body.count > 1
    assert body.actions == []
    # The cow walks into sight at the second read: bound then, and fought.
    body = SeenBody([], [cow()])
    result, clock = engage(body)
    assert result.success and body.count == 2
    assert body.actions[0].params["target_uuid"] == TARGET_UUID


def test_none_within_never_widens_requested_area():
    # A cow stays 13 blocks off; the call allows 8: never bound, the area never grows.
    body = SeenBody([cow(dist=13.0)])
    result, _clock = engage(body, within=8)
    assert (result.reason, result.can_retry) == ("none_within", False)
    assert result.metrics["max_range"] == 8 and result.metrics["searched"]["reads"] > 1
    assert body.actions == []
    # It walks within 8 during the search: bound then.
    body = SeenBody([cow(dist=13.0)], [cow(dist=6.0)])
    result, _clock = engage(body, within=8)
    assert result.success and body.actions[0].params["target_uuid"] == TARGET_UUID


def test_target_id_is_not_substituted():
    # Asked for one cow by its id: another cow in sight is never fought in its place.
    body = SeenBody([cow(uuid=OTHER_UUID)])
    result, _clock = engage(body, target=TARGET_UUID)
    assert result.reason == "target_not_found" and body.actions == []
    assert result.metrics["searched"]["reads"] > 1
    # The cow asked for comes into sight: that one, by its id.
    body = SeenBody([cow(uuid=OTHER_UUID)], [cow(uuid=OTHER_UUID), cow(dist=9.0)])
    result, _clock = engage(body, target=TARGET_UUID)
    assert result.success and body.actions[0].params["target_uuid"] == TARGET_UUID


def test_protection_does_not_wait_for_search():
    token = SCOPE_EXEMPT.set(True)
    try:
        body = SeenBody([], [cow()])
        result, clock = engage(body)
    finally:
        SCOPE_EXEMPT.reset(token)
    # One read, no wait: the empty end comes back at once, as before.
    assert (result.reason, result.can_retry) == ("target_not_found", True)
    assert body.count == 1 and clock.now == 0.0 and "searched" not in result.metrics


def test_missing_target_search_yields_to_live_contact_without_retargeting():
    from minebot.app.reflex_question import result_sentence
    from minebot.app.runner import _model_tool_payload

    mob = dict(id=OTHER_UUID, name="Drowned", hostile=True, health=20, nearest_dist=1.52,
               eye_to_body_clear=True, strikes_within=2.02, melee_contact=False)
    for change, interrupted in (({}, True), ({"nearest_dist": 5}, False),
                                ({"nearest_dist": 5, "melee_contact": True}, True),
                                ({"eye_to_body_clear": False}, False), ({"health": 0}, False),
                                ({"hostile": False}, False)):
        body = SeenBody([])
        body.get_context_entities = lambda: [dict(mob, **change)]
        result, clock = engage(body, target=TARGET_UUID)
        assert result.reason == "target_not_found" and not body.actions
        if interrupted:
            assert clock.now == 0 and result.metrics["searched"]["reads"] == 1
            assert "Drowned" in result.next_suggestion and OTHER_UUID in result.next_suggestion
            shown = _model_tool_payload("engage_entity", result.to_payload(), trace_ref="195")
            for receipt in (shown, result.to_payload()):
                words = result_sentence("engage_entity()", receipt)
                assert "matching entities" in words and "Drowned" in words
        else:
            assert body.count > 1 and "search_interrupted" not in result.metrics


def test_contact_arriving_during_search_releases_but_matching_target_still_binds():
    body = SeenBody([])
    mob = dict(id=OTHER_UUID, name="Drowned", hostile=True, nearest_dist=2, in_sight=True)
    body.get_context_entities = lambda: [mob] if body.count >= 2 else []
    result, clock = engage(body, target=TARGET_UUID)
    assert clock.now == combat.SEARCH_EVERY_S and not body.actions
    assert result.metrics["search_interrupted"] == "melee_contact"
    found = SeenBody([cow()])
    found.get_context_entities = lambda: [mob]
    assert engage(found, target=TARGET_UUID)[0].success
    assert found.actions[0].params["target_uuid"] == TARGET_UUID
