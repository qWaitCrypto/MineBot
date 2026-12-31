"""Results checked as they come back: the Body's own claim_check, and a layer's conclusion against exposure."""
from minebot.app import claims, fact_view, world_record
from minebot.app.body_loop import BodyLoop


def make(here=None, sealed=None, age=2):
    class Trace:
        events = []

        def emit(self, name, **fields):
            self.events.append({"event": name, **fields})

    class Body:
        def get_reflex_facts(self):
            facts = {"dimension": "minecraft:overworld", "snapshot_seq": 7, "exposure_cost": {"tick": 1, "age_ticks": age}}
            if here is not None:
                facts["exposure_here"] = here
            if sealed is not None:
                facts["exposure_sealed_here"] = sealed
            return facts

    class Runtime:
        trace = Trace()
        body = Body()

    Runtime.trace.events = []
    return Runtime, claims.ResultClaims(Runtime)


def cell(*sources, horizon=10.0):
    return {"cell": [1, 64, 2], "sources": list(sources), "earliest_s": min((s["earliest_s"] for s in sources if s["earliest_s"] is not None), default=None),
            "health_in_horizon": 3.0, "horizon_s": horizon}


ZOMBIE = {"id": "z1", "name": "zombie", "way": "melee", "earliest_s": 3.5, "health": 3.0, "via": "walk"}
BLOCKED = {"id": "c1", "name": "creeper", "way": "blast", "earliest_s": None, "health": 0.0, "via": "none"}


def events_of(runtime, name="contradiction"):
    return [e for e in runtime.trace.events if e["event"] == name]


def test_a_claim_check_that_does_not_hold_is_a_claim_contradiction_and_the_result_is_unchanged():
    runtime, watch = make()
    result = {"success": True, "reason": "arrived", "metrics": {"claim_check": {
        "claim": "arrived", "holds": False, "tick": 900, "why": "no solid block under the Body", "fact": {"cell": [4, 64, 4]}}}}
    before = repr(result)
    watch.observe("move_to", {}, result)
    (event,) = events_of(runtime)
    assert event["kind"] == "claim" and event["claim"] == "arrived" and event["tool"] == "move_to"
    assert event["why"] == "no solid block under the Body" and event["pos"] == [4, 64, 4]
    assert event["record"]["says"].startswith("move_to completed") and event["perceived"]["tick"] == 900
    assert repr(result) == before


def test_a_claim_that_holds_says_nothing_and_a_failed_check_is_claim_check_error():
    runtime, watch = make()
    watch.observe("place_block", {}, {"success": True, "metrics": {"claim_check": {"claim": "placed", "holds": True, "tick": 1}}})
    assert events_of(runtime) == []
    watch.observe("place_block", {}, {"success": True, "claim_check": {"error": "java.lang.IllegalStateException"}})
    (event,) = events_of(runtime)
    assert event["kind"] == "claim" and event["claim"] == "claim_check_error" and "IllegalState" in event["why"]


def test_the_same_result_seen_by_two_observers_is_one_event():
    runtime, watch = make()
    result = {"success": True, "metrics": {"claim_check": {"claim": "sealed", "holds": False, "tick": 5, "why": "blast"}}}
    watch.observe("shelter_in_place", {}, result)
    watch.observe("shelter_in_place", {}, result)
    assert len(events_of(runtime)) == 1


def test_move_away_that_says_away_while_a_source_reaches_the_cell_is_a_layer_contradiction():
    runtime, watch = make(here=cell(ZOMBIE))
    watch.observe("move_away", {}, {"success": True, "reason": "away"})
    (event,) = events_of(runtime)
    assert event["kind"] == "layer" and event["claim"] == "away" and event["pos"] == [1, 64, 2]
    assert "zombie by melee in 3.5 s" in event["perceived"]["says"] and event["perceived"]["source"] == "exposure_here"
    assert event["record"]["source"] == "move_away result" and event["snapshot_seq"] == 7
    assert event["fact"]["sources"][0]["id"] == "z1"


def test_a_clear_cell_an_unknown_reading_or_a_source_that_cannot_act_is_no_contradiction():
    for here, age in ((cell(), 2), (cell(BLOCKED), 2), (cell(ZOMBIE), 99), (None, 2)):
        runtime, watch = make(here=here, age=age)
        watch.observe("move_away", {}, {"success": True, "reason": "away"})
        assert events_of(runtime) == [], (here, age)
    runtime, watch = make(here=cell(ZOMBIE))
    watch.observe("move_away", {}, {"success": False, "reason": "no_route_found"})
    assert events_of(runtime) == []


def test_a_seal_reported_done_is_checked_against_the_sealed_cell_not_the_open_one():
    runtime, watch = make(here=cell(ZOMBIE), sealed=cell())
    watch.observe("shelter_in_place", {}, {"success": True, "reason": "shelter_sealed"})
    assert events_of(runtime) == []
    runtime, watch = make(here=cell(), sealed=cell(ZOMBIE))
    watch.observe("shelter_in_place", {"action": "seal"}, {"success": True, "reason": "shelter_sealed"})
    (event,) = events_of(runtime)
    assert event["kind"] == "layer" and event["claim"] == "sealed" and event["perceived"]["source"] == "exposure_sealed_here"
    # The Body's own sealed claim already false: one event, not two.
    runtime, watch = make(sealed=cell(ZOMBIE))
    watch.observe("shelter_in_place", {}, {"success": True, "reason": "shelter_sealed", "metrics": {
        "claim_check": {"claim": "sealed", "holds": False, "tick": 3, "why": "blast"}}})
    assert [e["kind"] for e in events_of(runtime)] == ["claim"]


def test_an_escape_that_ends_done_with_a_source_in_reach_is_a_layer_contradiction():
    runtime, watch = make(here=cell(ZOMBIE))
    for metrics in ({}, {"until_met": False}):
        watch.observe("pillar_up", {}, {"success": True, "reason": "pillar_height_reached", "metrics": metrics})
    assert not events_of(runtime)
    watch.observe("pillar_up", {}, {"success": True, "reason": "pillar_height_reached",
                                   "metrics": {"until_met": True, "until": {"within_s": 10, "max_damage": 0}}})
    (event,) = events_of(runtime)
    assert event["claim"] == "safe" and event["tool"] == "pillar_up"


def test_the_body_loop_checks_every_result_it_observes():
    runtime, _ = make(here=cell(ZOMBIE))
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = runtime
    loop._claims = claims.ResultClaims(runtime)
    loop.reconcile_ownership = lambda *a, **k: None
    loop.observe_call_result("move_away", {}, {"success": True, "reason": "away"})
    assert [e["claim"] for e in events_of(runtime)] == ["away"]


def test_one_event_shape_for_every_kind():
    event = world_record.contradiction_event("sight_not_there", record={"says": "a"}, perceived={"says": "b"})
    assert set(event) == {"kind", "dimension", "pos", "record", "perceived", "snapshot_seq", "sampled_at_ms"}
    full = world_record.contradiction_event("claim", record={"says": "a"}, perceived={"says": "b", "tick": 4},
                                            claim="arrived", why="w", tool="move_to", fact={"x": 1})
    assert set(full) >= set(event) | {"claim", "why", "tool", "fact"} and fact_view.contradiction_event is world_record.contradiction_event
