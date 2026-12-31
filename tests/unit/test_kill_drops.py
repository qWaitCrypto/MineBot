"""A kill picks up what it dropped in the same call, and says why not when it
cannot; while it does, supervision does not ask whether the kill's intent is
reached and cut the pickup off."""
from __future__ import annotations

from types import SimpleNamespace

from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app.execution_snapshot import ExecutionSnapshots
from minebot.body.combat import CombatTransactions
from minebot.body.pickup import PickupConfig, PickupTransactions
from minebot.contract import Event, PerceptionResult, ToolResult
from minebot.contract.execution import tool_observation_scope
from minebot.panel.projection import OBSERVER_ONLY_FIELDS, project_progress
from tests.unit.test_engage_runtime import TARGET_UUID, FakeBody


class KillBody(FakeBody):
    def await_action_terminal(self, action_id, timeout_s=15.0, **kwargs):
        event = super().await_action_terminal(action_id, timeout_s, **kwargs)
        return Event(seq=1, tick=1, bot="Bot1", name="engageDone",
                     data={**event.data, "target_last_pos": [4.5, 64.0, 1.5]})


class Pickups:
    """Each pickup_items call returns the next result; records the configs it was given."""

    def __init__(self, *results):
        self.results = list(results)
        self.configs = []

    def pickup_items(self, *, config=None, **kwargs):
        self.configs.append(config)
        return self.results.pop(0)


def _picked(**deltas):
    return ToolResult(True, "pickup_collected", False, metrics={"deltas": deltas})


def _missed(reason, **deltas):
    metrics = {"deltas": deltas}
    if reason == "pickup_candidate_domain_exhausted":
        metrics["pickup_process"] = {"scans": [dict(ok=True, complete=True, candidate_count=0)]}
    return ToolResult(False, reason, True, metrics=metrics)


def _kill(pickups, **kwargs):
    seen = []
    with tool_observation_scope("call-1", seen.append):
        result = CombatTransactions(KillBody(), pickup=pickups, settle=lambda s: None).engage_entity(
            "zombie", pick_up_drops=True, **kwargs)
    return result, seen


def test_a_kill_picks_up_what_fell_where_it_died():
    pickups = Pickups(_picked(mutton=1, white_wool=1), _missed("pickup_candidate_domain_exhausted"))
    result, seen = _kill(pickups)
    assert result.success and result.reason == "killed"
    assert result.metrics["drops"] == {"taken": {"mutton": 1, "white_wool": 1}, "left": None,
                                       "pickup_reason": "pickup_candidate_domain_exhausted", "remaining_candidates": 0}
    # A Body that keeps no sample from before the fight: the drops are those where the target died.
    assert pickups.configs[0].around == (4.5, 64.0, 1.5)
    assert result.next_suggestion is None
    assert {"phase": "picking up what the kill dropped", "finishing": "picking up what the kill dropped"} in seen


def test_drops_left_on_the_ground_are_said_with_the_true_reason():
    result, _seen = _kill(Pickups(_missed("pickup_navigation_no_path")))
    assert result.success and result.metrics["drops"]["left"] == "the way to them failed (no_path)"
    assert "the way to them failed (no_path)" in result.next_suggestion
    pickups = Pickups(_missed("pickup_candidate_domain_exhausted"), _missed("pickup_candidate_domain_exhausted"))
    result, _seen = _kill(pickups)
    assert result.metrics["drops"]["left"] == "no eligible drops on the final scan"
    assert len(pickups.configs) == 2  # nothing seen at first is looked for once more
    result, _seen = _kill(Pickups(_picked(beef=1), _missed("inventory_full")))
    assert result.metrics["drops"] == {"taken": {"beef": 1}, "left": "the bag is full", "pickup_reason": "inventory_full"}


def test_a_fight_that_does_not_ask_for_drops_picks_nothing_up():
    pickups = Pickups()
    result = CombatTransactions(KillBody(), pickup=pickups, settle=lambda s: None).engage_entity("zombie")
    assert result.success and "drops" not in result.metrics and pickups.configs == []


class ItemsBody:
    def perceive(self, scope, params):
        entities = [{"id": "near", "type": "item", "name": "Mutton", "pos": [4.2, 64.0, 1.0]},
                    {"id": "far", "type": "item", "name": "Rotten Flesh", "pos": [-5.0, 64.0, -5.0]}]
        return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                data={"entities": entities}, uncertainty=[])


def test_the_drop_pickup_routes_only_to_what_lies_where_the_kill_fell():
    pickup = PickupTransactions(ItemsBody(), None)
    candidates, metrics = pickup._scan_candidates(PickupConfig(around=(4.5, 64.0, 1.5), around_radius=3.0))
    assert [candidate.entity_id for candidate in candidates] == ["near"] and metrics["filtered_count"] == 1
    everything, _metrics = pickup._scan_candidates(PickupConfig())
    assert [candidate.entity_id for candidate in everything] == ["near", "far"]


def test_a_finishing_call_is_not_asked_whether_its_intent_is_reached():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "engage_entity")
    snapshots.running("call-1")
    snapshots.observe("call-1", {"phase": "picking up what the kill dropped", "finishing": "picking up what the kill dropped"})
    snapshots.observe("call-1", {"pathing": True, "navigation": {"calculating": False}})
    execution = snapshots.current()
    assert execution["facts"]["finishing"] == "picking up what the kill dropped"
    supervisor = CallSupervisor(SimpleNamespace(decision_client=SimpleNamespace()))
    tool = SimpleNamespace(name="engage_entity")
    context = {"intent": "the nearest sheep is dead and what it dropped is picked up", "is_plan": True}
    options = {"keep_going": "Keep going", "call_agent": "Hand back"}
    asked = supervisor._question("call-1", tool, {"target": "sheep"}, {"facts": {}, "state": "running"}, idle_s=0,
                                 purpose="running_frame", supervision_context=context, options=options)
    assert "_done" in asked
    finishing = supervisor._question("call-1", tool, {"target": "sheep"}, {**execution, "state": "running"}, idle_s=0,
                                     purpose="running_frame", supervision_context=context, options=options)
    assert "_done" not in finishing


def test_the_screen_flag_reaches_the_trace_and_stays_out_of_body_state():
    assert project_progress({"screen_work": True, "pathing": False})["screen_work"] is True
    assert "screen_work" in OBSERVER_ONLY_FIELDS


def _slots(*stacks, free=0):
    """36 bag slots: the given (item, count, max) stacks, then cobblestone, then free empty slots."""
    rows = [{"slot": i, "slotType": "hotbar" if i < 9 else "inventory", "item": "minecraft:" + item, "count": count,
             "maxStack": most, "empty": False} for i, (item, count, most) in enumerate(stacks)]
    while len(rows) < 36 - free:
        rows.append({"slot": len(rows), "slotType": "inventory", "item": "minecraft:cobblestone", "count": 64,
                     "maxStack": 64, "empty": False})
    while len(rows) < 36:
        rows.append({"slot": len(rows), "slotType": "inventory", "count": 0, "empty": True})
    return rows


class FieldBody(KillBody):
    """Items on the ground over time and a bag of slots; nearbyEntities lists the item entities."""

    def __init__(self, ground, bag):
        super().__init__()
        self.before = list(ground[0])  # the last sample before the fight
        self.ground = list(ground[1:]) or [[]]  # one list of item entities per item read, the last one repeats
        self.bag = bag

    def get_context_entities(self):
        return tuple(self.before)

    def perceive(self, scope, params):
        if scope == "inventory":
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"slots": self.bag}, uncertainty=[])
        if scope == "nearbyEntities" and params.get("types") == ["item"]:
            items = self.ground.pop(0) if len(self.ground) > 1 else self.ground[0]
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"entities": items}, uncertainty=[])
        return super().perceive(scope, params)


def _item(entity_id, item, pos=(4.0, 64.0, 1.0)):
    return {"id": entity_id, "type": "item", "item": item, "pos": list(pos)}


class Room:
    def __init__(self, body, free_after=True):
        self.body, self.free_after, self.calls = body, free_after, []

    def make_room(self, **kwargs):
        self.calls.append(kwargs)
        if not self.free_after:
            return ToolResult(False, "inventory_full", False)
        self.body.bag = _slots(free=1)
        return ToolResult(True, "room_made", False)


def test_a_full_bag_makes_room_before_the_pickup_and_keeps_the_drop():
    old = _item("old", "dirt", (-9.0, 64.0, 0.0))
    body = FieldBody([[old], [old, _item("pork", "porkchop")]], _slots())
    room = Room(body)
    pickups = Pickups(_picked(porkchop=2), _missed("pickup_candidate_domain_exhausted"))
    result = CombatTransactions(body, pickup=pickups, inventory=room, settle=lambda s: None).engage_entity(
        "zombie", pick_up_drops=True)
    assert result.metrics["drops"]["taken"] == {"porkchop": 2} and result.metrics["drops"]["left"] is None
    assert len(room.calls) == 1
    # What lay there before is passed over.
    assert "old" in pickups.configs[0].exclude_ids


def test_a_drop_that_tops_up_a_stack_needs_no_room():
    body = FieldBody([[], [_item("pork", "porkchop")]], _slots(("porkchop", 3, 64)))
    room = Room(body)
    pickups = Pickups(_picked(porkchop=1), _missed("pickup_candidate_domain_exhausted"))
    CombatTransactions(body, pickup=pickups, inventory=room, settle=lambda s: None).engage_entity(
        "zombie", pick_up_drops=True)
    assert room.calls == []
    # A stack at its most (16 pearls) takes no more.
    body = FieldBody([[], [_item("pearl", "ender_pearl")]], _slots(("ender_pearl", 16, 16)))
    room = Room(body)
    CombatTransactions(body, pickup=Pickups(_picked(ender_pearl=1), _missed("pickup_candidate_domain_exhausted")),
                       inventory=room, settle=lambda s: None).engage_entity("zombie", pick_up_drops=True)
    assert len(room.calls) == 1


def test_a_pickup_the_bag_stopped_makes_room_and_tries_again_in_the_same_call():
    body = FieldBody([[], [], [_item("bone", "bone")]], _slots(free=1))
    room = Room(body)
    pickups = Pickups(_missed("inventory_full"), _picked(bone=1), _missed("pickup_candidate_domain_exhausted"))
    result = CombatTransactions(body, pickup=pickups, inventory=room, settle=lambda s: None).engage_entity(
        "zombie", pick_up_drops=True)
    body.bag = _slots()  # (the first pickup filled the last slot)
    assert result.metrics["drops"]["taken"] == {"bone": 1}
    assert len(pickups.configs) >= 2


def test_a_bag_no_room_can_be_made_in_says_the_bag_is_full():
    body = FieldBody([[], [_item("pork", "porkchop")]], _slots())
    pickups = Pickups()
    result = CombatTransactions(body, pickup=pickups, inventory=Room(body, free_after=False),
                                settle=lambda s: None).engage_entity("zombie", pick_up_drops=True)
    assert result.metrics["drops"]["left"] == "the bag is full" and pickups.configs == []


def test_with_a_sample_from_before_the_fight_the_drops_are_what_appeared_since():
    body = FieldBody([[], [_item("pork", "porkchop", (-6.0, 64.0, 0.0))]], _slots(free=3))
    pickups = Pickups(_picked(porkchop=1), _missed("pickup_candidate_domain_exhausted"))
    CombatTransactions(body, pickup=pickups, settle=lambda s: None).engage_entity("zombie", pick_up_drops=True)
    assert pickups.configs[0].around is None and pickups.configs[0].exclude_ids == frozenset()


def test_the_scan_passes_over_excluded_items_and_keeps_only_the_named_ones():
    pickup = PickupTransactions(ItemsBody(), None)
    kept, _m = pickup._scan_candidates(PickupConfig(exclude_ids=frozenset({"near"})))
    assert [candidate.entity_id for candidate in kept] == ["far"]
    only, _m = pickup._scan_candidates(PickupConfig(only_ids=frozenset({"near"})))
    assert [candidate.entity_id for candidate in only] == ["near"]


def test_mixed_fight_report_separates_observed_deaths_from_pickup():
    from minebot.app.body_program import Result
    from minebot.app.runner import _model_tool_payload

    class Sweep(KillBody):
        def await_action_terminal(self, action_id, **kwargs):
            event = super().await_action_terminal(action_id, **kwargs)
            event.data.update(kills=3, deaths_by_type={"zombie": 2, "skeleton": 1},
                              last_kill_pos=[4.5, 64, 1.5])
            return event

    pickups = Pickups(_missed("pickup_candidate_domain_exhausted"), _missed("pickup_candidate_domain_exhausted"))
    result = CombatTransactions(Sweep(), pickup=pickups, settle=lambda s: None).engage_entity(
        "zombie", pick_up_drops=True)
    assert result.next_suggestion is None
    payload = _model_tool_payload("engage_entity", result.to_payload(), trace_ref="sweep")
    report = Result.from_payload("engage_entity", payload).report()
    assert report["kills"] == 3 and report["deaths_by_type"] == {"zombie": 2, "skeleton": 1}
    assert report["last_kill_pos"] == [4.5, 64, 1.5]
    assert report["drops"]["taken"] == {} and "no eligible drops" in report["drops"]["left"]
    assert report["drops"]["remaining_candidates"] == 0


def test_dead_target_alone_does_not_cancel_bounded_pickup():
    from minebot.app.body_loop import BodyLoop

    def settling(**facts):
        return BodyLoop._finishing_safe_pickup({"tool": "engage_entity", "facts": facts})

    clear = dict(finishing="picking up what the kill dropped", entities=[], health=20)
    assert settling(**clear)
    for change in (dict(stale=True), dict(missing=True), dict(on_fire=True),
                   dict(recently_hurt=True), dict(entities=None), dict(finishing=None),
                   dict(hostiles=[{"id": "z", "type": "zombie", "hostile": True, "dist2": 4}])):
        assert not settling(**{**clear, **change}), change


def test_exhausted_stands_do_not_prove_the_ground_is_empty():
    for complete, candidates in [(False, []), (True, [{"item": "bone", "pos": [4, 64, 1]}])]:
        miss = _missed("pickup_candidate_domain_exhausted")
        miss.metrics["pickup_process"] = {"scans": [dict(ok=True, complete=complete,
            candidate_count=len(candidates), candidates=candidates)]}
        result, _ = _kill(Pickups(miss, miss))
        drops = result.metrics["drops"]
        assert "remaining_candidates" not in drops
        assert "no eligible drops" not in drops["left"]
        if candidates:
            assert "bone" in drops["left"] and "[4, 64, 1]" in drops["left"]


def test_final_success_does_not_imply_an_empty_rescan():
    from minebot.body.combat import DROP_ROUNDS
    result, _ = _kill(Pickups(*[_picked(bone=1) for _ in range(DROP_ROUNDS)]))
    drops = result.metrics["drops"]
    assert drops["taken"] == {"bone": DROP_ROUNDS}
    assert "remaining_candidates" not in drops and "unknown" in drops["left"]
