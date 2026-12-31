"""A use's receipt says what the click hit, what the server said, what changed, and what the walk there edited."""

from minebot.app.body_capability_tools import _go_to_bed_tool
from minebot.app.runner import _model_tool_payload
from minebot.body.interaction import InteractionTransactions
from minebot.body.use_receipt import UseCursor, use_receipt
from tests.unit.test_interaction_runtime import FakeInteractionBody, state_at

HEAD = (2, 64, 0)


class ClientSaid(FakeInteractionBody):
    """The client's facts: an old message before the use, the server's refusal and the click after it."""

    facts = {"game_messages": [{"seq": 4, "key": "block.minecraft.bed.no_sleep", "text": "old"}],
             "last_use": {"seq": 9, "pos": [0, 63, 0], "block": "grass_block"}}

    def get_reflex_facts(self):
        return self.facts

    def server_answers(self, key, text):
        self.facts = {"game_messages": [*self.facts["game_messages"], {"seq": 5, "key": key, "text": text}],
                      "last_use": {"seq": 10, "pos": list(HEAD), "block": "red_bed"}}


def refused_bed(key, text, blocks=None):
    body = ClientSaid(
        entities=[],
        block_states={HEAD: ("minecraft:red_bed", "SOLID", {"part": "head", "facing": "east"}), **(blocks or {})},
        states=[state_at((0, 64, 0), sleeping=False, time=18000), state_at((0, 64, 0), sleeping=False, time=18000)],
    )
    runtime = InteractionTransactions(body)
    original = runtime._use_empty_hand

    def use(**kwargs):
        result = original(**kwargs)
        body.server_answers(key, text)
        return result

    runtime._use_empty_hand = use
    return runtime.go_to_bed(search_radius=8)


def test_obstructed_bed_names_the_block_over_its_head():
    result = refused_bed("block.minecraft.bed.obstructed", "This bed is obstructed",
                         {(2, 65, 0): ("minecraft:cobblestone", "SOLID")})

    assert not result.success and result.reason == "bed_obstructed"
    assert result.metrics["blocked_by"] == [{"pos": [2, 65, 0], "type": "cobblestone"}]
    assert "[2, 65, 0]" in result.next_suggestion
    receipt = result.metrics["use_receipt"]
    assert receipt["hit"] == {"pos": list(HEAD), "block": "red_bed"}
    assert receipt["server_said"] == [{"key": "block.minecraft.bed.obstructed", "text": "This bed is obstructed"}]
    assert receipt["changed"] is False


def test_each_bed_refusal_has_its_own_reason():
    for key, reason in (("block.minecraft.bed.not_safe", "bed_not_safe_monsters_nearby"),
                        ("block.minecraft.bed.no_sleep", "bed_too_early"),
                        ("block.minecraft.bed.occupied", "bed_occupied"),
                        ("block.minecraft.bed.too_far_away", "bed_too_far")):
        result = refused_bed(key, "said")
        assert (result.reason, result.can_retry) == (reason, True)


def test_the_model_reads_the_receipt():
    result = refused_bed("block.minecraft.bed.obstructed", "This bed is obstructed",
                         {(2, 65, 0): ("minecraft:cobblestone", "SOLID")})

    projector = _go_to_bed_tool(None).projector
    shown = _model_tool_payload("go_to_bed", result.to_payload(), trace_ref="t", projector=projector)

    assert shown["reason"] == "bed_obstructed"
    assert shown["summary"]["blocked_by"] == [{"pos": [2, 65, 0], "type": "cobblestone"}]
    assert shown["summary"]["use_receipt"]["server_said"][0]["key"] == "block.minecraft.bed.obstructed"


def edits(action_id, kind, *cells):
    return {"world_edit_receipt": {"action_id": action_id, "edits": [
        {"index": index, "pos": list(pos), "op": op, "action_kind": kind} for index, (op, pos) in enumerate(cells)]}}


class Facts:
    def __init__(self, facts):
        self.facts = facts

    def get_reflex_facts(self):
        return self.facts


def test_the_walk_there_counts_its_broken_and_placed_cells_but_not_the_click():
    shaft = [("break", (-228, y, -35)) for y in range(70, 56, -1)]
    walk = edits("nav-1", "navigateTo", *shaft, ("place", (-228, 57, -34)))
    metrics = {
        "approach": {"navigated": True, "attempts": [{"result": {"metrics": walk}}, {"result": {"metrics": walk}}]},
        "use": {"metrics": edits("use-1", "useItem", ("place", (-227, 56, -35)))},
        "watched_item_deltas": {"bucket": 0, "water_bucket": 0},
    }

    receipt = use_receipt(Facts({"game_messages": []}), UseCursor(0, 0), metrics).payload()

    assert receipt["broke"] == {"count": 14, "cells": ["-228,70,-35", "-228,69,-35", "-228,68,-35",
                                                      "-228,67,-35", "-228,66,-35", "-228,65,-35"]}
    assert receipt["placed"] == {"count": 1, "cells": ["-228,57,-34"]}
    assert receipt["hit"] is None and receipt["changed"] is False


def test_a_change_is_read_from_the_tools_own_measures():
    cursor = UseCursor(0, 0)
    body = Facts({})
    assert use_receipt(body, cursor, {"watched_item_deltas": {"bucket": -1, "water_bucket": 1}}).changed is True
    assert use_receipt(body, cursor, {"target_before": {"type": "oak_door", "properties": {"open": "false"}},
                                      "target_after": {"type": "oak_door", "properties": {"open": "true"}}}).changed is True
    assert use_receipt(body, cursor, {"item": "bucket"}).changed is None


def test_without_client_facts_the_receipt_claims_no_hit():
    receipt = use_receipt(object(), None, {}).payload()

    assert "hit" not in receipt and "server_said" not in receipt
