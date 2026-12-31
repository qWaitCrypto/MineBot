"""Offline inventory, world and interruption scenarios."""
from dataclasses import replace
from types import SimpleNamespace

from minebot.app.runtime_trace import RuntimeTrace
from minebot.app.work_record import WorkRecordStore, InterruptionCause
from minebot.app.world_record import WorldRecord, observe_tool_result, place_id
from minebot.body.container import ContainerTransactions
from minebot.body.furnace import _plan_clear
from minebot.body.inventory import InventoryTransactions
from minebot.contract import InventorySlot, ToolResult
from tests.unit.test_container_runtime import FakeContainerBody, perception, slot
from tests.unit.test_inventory_runtime import FakeInventoryBody, perception as bag
from tests.unit.test_storage_tools import storage, OVERWORLD, CHEST_A, CHEST_B
from tests.unit.test_work_record import attempt


def test_capacity_reserves_each_new_stack_and_reads_unknown():
    from minebot.body.capacity import check_capacity
    body = Boxes()
    body.bag = [slot(i, 'stone', 64) for i in range(36)]
    body.bag[0] = slot(0, 'raw_iron', 59)
    check = check_capacity(body, {'raw_iron': 5})
    assert check['fit_by_item'] == {'raw_iron': 5} and check['fits']
    body.bag[-1] = slot(35)
    check = check_capacity(body, {'coal': 1, 'gold_ingot': 1})
    assert not check['fits'] and check['missing_slots'] == 1
    assert check_capacity(body, {'coal': 1, 'gold_ingot': 1}, consumed={0: 59})['fits']
    assert check['snapshot_seq'] == 1


def test_furnace_output_can_top_up_an_occupied_bag():
    slots = [InventorySlot.from_payload(slot(i, 'stone', 64)) for i in range(36)]
    slots[2] = InventorySlot.from_payload(slot(2, 'iron_ingot', 60))
    plan = _plan_clear(CHEST_A, [InventorySlot.from_payload(slot(2, 'iron_ingot', 4))], slots)
    assert plan.moves and plan.moves[0]['bot_slot'] == 2


def test_native_collection_uses_the_last_stack_space():
    from tests.unit.test_native_admission import NativeBody, _collect
    body = NativeBody({'stone_pickaxe': 1, 'cobblestone': 63}, gain_per_action=1)
    original = body.perceive
    def read(scope, params):
        if scope != 'inventory':
            return original(scope, params)
        return perception(scope, [slot(0, 'cobblestone', body.inventory['cobblestone'])]
                          + [slot(i, 'stone', 64) for i in range(1, 36)])
    body.perceive = read
    assert _collect(body, 1).success
    assert _collect(body, 1).reason == 'inventory_full' and len(body.actions) == 1


class Boxes(FakeContainerBody):
    def __init__(self):
        super().__init__([], [], block_states={p: ('chest', 'SOLID') for p in (CHEST_A, CHEST_B)})
        self.bag = [slot(0, 'dirt', 8)] + [slot(i) for i in range(1, 36)]
        self.boxes = {CHEST_A: [slot(i, 'stone', 64) for i in range(27)],
                      CHEST_B: [slot(i) for i in range(54)]}
        self.state = SimpleNamespace(pos=(11, 64, 11), dimension=OVERWORLD, snapshot_seq=1)

    def get_state(self):
        return self.state

    def perceive(self, scope, params):
        if scope in ('container', 'inventory'):
            rows = self.bag if scope == 'inventory' else self.boxes[tuple(params['pos'])]
            sample = perception(scope, list(rows))
            return replace(sample, data={**sample.data, 'snapshot_seq': self.state.snapshot_seq})
        return super().perceive(scope, params)

    def await_action_terminal(self, action_id, timeout_s):
        p = self.actions[-1].params
        sign = 1 if p['direction'] == 'bot_to_container' else -1
        box = self.boxes[tuple(p['pos'])]
        for rows, key, delta in ((self.bag, 'bot_slot', -sign), (box, 'container_slot', sign)):
            i = p[key]
            rows[i] = slot(i, p['item'], rows[i]['count'] + delta * p['count'])
        self.state.snapshot_seq += 1
        return super().await_action_terminal(action_id, timeout_s)


def test_placement_does_not_authorize_anchor_and_full_box_hands_off(tmp_path):
    body, world, trace = Boxes(), WorldRecord(tmp_path / 'world'), RuntimeTrace()
    anchor = [11, 64, 11]
    def mark(pos, **fields):
        return dict(id=place_id(OVERWORLD, pos), dimension=OVERWORLD, pos=list(pos), **fields)
    world.mark_places([mark(anchor, role='home', name='hut', holds=['*'])])
    for pos in body.boxes:
        receipt = {'dimension': OVERWORLD, 'edits': [{'pos': list(pos), 'before': 'air', 'after': 'chest'}]}
        observe_tool_result(world, 'place_here', {}, ToolResult(True, 'placed', False,
                            metrics={'world_edit_receipt': receipt}), OVERWORLD, body=body, emit=trace.emit)
        assert world.place(OVERWORLD, pos)['complete']
    def txn():
        return storage(body, ContainerTransactions(body), profile=world.sites(), record=world)
    refused = txn().store_items(keep=[])
    assert not body.actions and len(refused.metrics['candidates']) == 2
    world.mark_places([mark(p, holds=['dirt']) for p in body.boxes])
    result = txn().store_items(keep=[])
    assert result.success and result.metrics['net_free_slots'] == 1
    assert [a.params['pos'] for a in body.actions] == [list(CHEST_B)]
    observe_tool_result(world, 'store_items', {}, result, OVERWORLD, emit=trace.emit)
    assert txn().take_items(items={'dirt': 3}).success and body.bag[0]['count'] == 3
    assert not any(p.get('x') == 11 for scope, p in body.perceptions if scope == 'blockAt')


def test_partial_transfer_protection_and_recheck(tmp_path):
    body, world = Boxes(), WorldRecord(tmp_path / 'world')
    body.boxes[CHEST_A][0] = slot(0, 'dirt', 61)
    profile = {'home': {'pos': [11, 64, 11], 'storage': [{'pos': CHEST_A, 'holds': ['*']}]}}
    txn = storage(body, ContainerTransactions(body), profile=profile, record=world)
    result = txn.store_items(keep=[])
    assert result.metrics['stored'][0]['count'] == 3 and result.metrics['net_free_slots'] == 0
    observe_tool_result(world, 'store_items', {}, result, OVERWORLD)
    records = WorkRecordStore(RuntimeTrace().emit)
    work = attempt(records)
    records.storage_step('program', result.metrics['settlements'][-1])
    records.interrupt('program', 'danger', InterruptionCause.PROTECTION_PREEMPTION)
    resumed = records.handoff('program', 'agent_program', 'safe', suspended_id=work.id)
    assert resumed.id == work.id and resumed.storage['remaining'] == 5
    from minebot.app import commit_next
    stored = commit_next.counts_of('transfer_container_item',
                                   {'item': 'dirt', 'count': 8, 'direction': 'bot_to_container'}, None, None)
    assert commit_next.credited(stored, result.metrics['settlements']) == {'dirt': 3}
    assert txn.take_items(items={'dirt': 3}).success and body.bag[0]['count'] == 8
    for block, status in [('unknown', 'unloaded'), ('air', 'destroyed')]:
        body.block_states[CHEST_A] = (block, 'UNKNOWN' if block == 'unknown' else 'CLEAR')
        failed = txn.store_items(keep=[])
        assert failed.metrics['not_stored'][0]['why'] == status
        observe_tool_result(world, 'store_items', {}, failed, OVERWORLD)
        assert bool(world.place(OVERWORLD, CHEST_A).get('gone')) == (status == 'destroyed')


def test_free_slot_goal_stops_a_batch_on_the_first_fresh_proof():
    body = Boxes()
    body.bag[1] = slot(1, 'stone', 2)
    profile = {'home': {'pos': [11, 64, 11], 'storage': [{'pos': CHEST_B, 'holds': ['*']}]}}
    txn = storage(body, ContainerTransactions(body), profile=profile)
    result = txn.store_items(keep=[], free_slots=35)
    assert result.success and result.metrics['net_free_slots'] == 1
    assert txn.store_items(keep=[], free_slots=35).success and len(body.actions) == 1


def test_before_walking_reserve_both_new_kinds(tmp_path):
    body, world = Boxes(), WorldRecord(tmp_path / 'world')
    body.bag = [slot(i, 'stone', 64) for i in range(35)] + [slot(35)]
    world.container_seen(OVERWORLD, CHEST_B, {'coal': 1, 'dirt': 1}, complete=True,
                         source='read_container', block='chest')
    result = storage(body, ContainerTransactions(body), record=world).take_items(items={'coal': 1, 'dirt': 1})
    assert result.reason == 'inventory_full' and result.metrics['missing_slots'] == 1
    assert not body.actions and not body.perceptions


def test_make_room_uses_only_the_spare_stack_in_an_authorized_box_in_reach(tmp_path):
    body, world = Boxes(), WorldRecord(tmp_path / 'world')
    body.bag = [slot(i, 'cobblestone', 64) for i in range(36)]
    world.container_seen(OVERWORLD, CHEST_B, {}, complete=True, source='read_container', block='chest')
    profile = {'home': {'pos': [11, 64, 11], 'storage': [{'pos': CHEST_B, 'holds': ['cobblestone']}]}}
    txn = storage(body, ContainerTransactions(body), profile=profile, record=world)
    result = InventoryTransactions(body, storage=txn).make_room(keep_slots=frozenset({0}))
    assert result.success and result.metrics['net_free_slots'] == 1
    assert len(body.actions) == 1 and body.actions[0].name == 'containerTransfer'
    assert body.actions[0].params['bot_slot'] == 1 and body.bag[0]['count'] == 64


def test_make_room_stores_any_kind_a_chest_in_reach_holds_and_keeps_the_lone_tool(tmp_path):
    # A bag full of ores, seeds and rotten flesh, no ground block in it: storing loses nothing, so no kind is held back.
    body, world = Boxes(), WorldRecord(tmp_path / 'world')
    body.bag = ([slot(0, 'iron_pickaxe', 1), slot(1, 'rotten_flesh', 3)]
                + [slot(i, ('raw_iron', 'wheat_seeds')[i % 2], 64) for i in range(2, 36)])
    world.container_seen(OVERWORLD, CHEST_B, {}, complete=True, source='read_container', block='chest')
    profile = {'home': {'pos': [11, 64, 11], 'storage': [{'pos': CHEST_B, 'holds': ['*']}]}}
    txn = storage(body, ContainerTransactions(body), profile=profile, record=world)
    result = InventoryTransactions(body, storage=txn).make_room(slots=1)
    assert result.success and result.reason == 'room_made'
    assert [a.name for a in body.actions] == ['containerTransfer']
    assert body.actions[0].params['item'] != 'iron_pickaxe' and body.bag[0]['count'] == 1
    # A chest that holds only rotten flesh takes its lone piece: no count filter either.
    body.bag = [slot(0, 'iron_pickaxe', 1), slot(1, 'rotten_flesh', 1)] + [slot(i, 'raw_iron', 64) for i in range(2, 36)]
    body.actions.clear()
    profile['home']['storage'] = [{'pos': CHEST_B, 'holds': ['rotten_flesh']}]
    result = InventoryTransactions(body, storage=txn).make_room(slots=1)
    assert result.success and [a.params['item'] for a in body.actions] == ['rotten_flesh']


def test_returned_discard_revisit_and_delivery(monkeypatch):
    monkeypatch.setattr('minebot.body.inventory.time.sleep', lambda _: None)
    def body(**kwargs):
        return FakeInventoryBody([bag([slot(0, 'dirt', 8)] + [slot(i) for i in range(1, 36)])],
                                 drop_delta=8, **kwargs)
    closed = InventoryTransactions(body(picked_back=8)).discard_item(item='dirt', count=8)
    assert closed.metrics['net_free_slots'] == 0 and not closed.success
    assert '8 came back into the inventory' in closed.next_suggestion
    left = InventoryTransactions(body(floor=True)).discard_item(item='dirt', count=8)
    assert left.metrics['net_free_slots'] == 1 and left.success
    assert left.next_suggestion is None and "retreat" not in left.metrics
    from minebot.body.capacity import revisit_discard
    assert revisit_discard(left.metrics, (0, 64, 0), {'dirt': 8}) == {'same_kind_gain': 8, 'identity': 'unknown'}
    sent = InventoryTransactions(body(entities=[{'id': 'peer', 'dist2': 4, 'pos': [2.5, 64.0, 0.5]}])).discard_item(
        item='dirt', count=8, target_entity_id='peer')
    assert sent.success and 'net_free_slots' not in sent.metrics
    assert sent.next_suggestion is None


def test_store_keeps_the_requested_amount_across_boxes():
    body = Boxes()
    body.bag[0:4] = [slot(0, 'dirt', 64), slot(1, 'dirt', 64), slot(2, 'dirt', 20), slot(3, 'coal', 6)]
    body.boxes[CHEST_A][0] = slot(0, 'dirt', 55)
    profile = {'home': {'pos': [11, 64, 11], 'storage': [{'pos': p, 'holds': ['*']} for p in body.boxes]}}
    txn = storage(body, ContainerTransactions(body), profile=profile)
    result = txn.store_items(keep={'minecraft:dirt': 64, 'COAL': 9})
    assert result.success, result.to_payload()
    assert [r['count'] for r in result.metrics['stored']] == [9, 75]
    assert all(r['item'] == 'dirt' for r in result.metrics['stored'])
    assert result.metrics['settlements'][-1]['bag_after']['items'] == {'dirt': 64, 'coal': 6}
    assert result.metrics['net_free_slots'] == 1
    assert txn.store_items(keep={'dirt': 64}, only=['dirt']).reason == 'nothing_to_store'
    assert txn.store_items(keep={'dirt': 0}, only=['dirt']).success
    assert body.bag[3]['count'] == 6


def test_keep_amount_is_checked_again_after_walking_to_the_box(monkeypatch):
    body = Boxes()
    profile = {'home': {'pos': [11, 64, 11], 'storage': [{'pos': CHEST_B, 'holds': ['*']}]}}
    txn = storage(body, ContainerTransactions(body), profile=profile)

    def arrive(*args, **kwargs):
        body.bag[0] = slot(0, 'dirt', 5)
        return {}

    monkeypatch.setattr('minebot.body.storage.ensure_interaction_range', arrive)
    result = txn.store_items(keep={'dirt': 3})
    assert body.bag[0]['count'] == 3
    assert body.boxes[CHEST_B][0]['count'] == 2
    assert result.metrics['stored'][0]['count'] == 2
    assert not result.success and result.metrics['not_stored'][0]['count'] == 3


def test_storage_rereads_slots_that_move_to_the_hotbar_between_transfers():
    class Restock(Boxes):
        def await_action_terminal(self, action_id, timeout_s):
            event = super().await_action_terminal(action_id, timeout_s)
            if self.actions[-1].params["bot_slot"] == 8 and not self.bag[8]["count"]:
                for index in (17, 18, 19):
                    if count := self.bag[index]["count"]:
                        self.bag[8], self.bag[index] = slot(8, 'cobblestone', count), slot(index)
                        break
            return event
    body = Restock()
    body.bag[8] = slot(8, 'cobblestone', 64)
    body.bag[17:20] = [slot(i, 'cobblestone', n) for i, n in ((17, 64), (18, 64), (19, 11))]
    result = ContainerTransactions(body).transfer_item(
        CHEST_B, item='cobblestone', count=139, direction='bot_to_container', min_carried=64)
    assert result.success and result.metrics["moved_count"] == 139
    assert [a.params['bot_slot'] for a in body.actions] == [8, 8, 8]
    assert result.metrics["settlements"][0]["bag_after"]["items"]["cobblestone"] == 64
    assert result.metrics["container_items"] == {"cobblestone": 139}


def test_take_uses_the_new_destination_when_the_first_stack_moves_in_the_bag():
    class Restock(Boxes):
        def await_action_terminal(self, action_id, timeout_s):
            event = super().await_action_terminal(action_id, timeout_s)
            if len(self.actions) == 1:
                self.bag[1], self.bag[0] = slot(1, "dirt", 10), slot(0, "coal", 8)
            return event
    body = Restock()
    body.bag[1] = slot(1, 'coal', 8)
    body.boxes[CHEST_B][0:2] = [slot(0, "dirt", 2), slot(1, "dirt", 10)]
    result = ContainerTransactions(body).transfer_item(CHEST_B, item='dirt', count=8, direction='container_to_bot')
    assert result.success and result.metrics['moved_count'] == 8
    assert [a.params['bot_slot'] for a in body.actions] == [0, 1]
    assert result.metrics['settlements'][0]['bag_after']['items'] == {'coal': 8, 'dirt': 16}


def test_interrupted_storage_does_not_report_the_other_authorized_items_as_unplanned():
    class InterruptedBoxes(Boxes):
        def await_action_terminal(self, action_id, timeout_s):
            event = super().await_action_terminal(action_id, timeout_s)
            # Execution and the two observed inventories no longer agree.
            self.bag[0] = slot(0, "dirt", 1)
            return event
    body = InterruptedBoxes()
    body.bag[1] = slot(1, 'coal', 5)
    body.bag[2] = slot(2, 'redstone', 3)
    profile = {'home': {'pos': [11, 64, 11], 'storage': [{'pos': CHEST_B, 'holds': ['dirt', 'coal']}]}}
    result = storage(body, ContainerTransactions(body), profile=profile).store_items(keep=[])
    assert not result.success and result.reason == 'transfer_unverified'
    assert len(body.actions) == 1
    why = {row['item']: row['why'] for row in result.metrics['not_stored']}
    assert why['coal'] == 'batch_stopped' and 'no container' in why['redstone']


def test_between_clicks_an_unverified_count_stops_the_batch_before_any_second_click():
    class Swapped(Boxes):
        def await_action_terminal(self, action_id, timeout_s):
            event = super().await_action_terminal(action_id, timeout_s)
            self.boxes[CHEST_B][0] = slot(0, 'dirt', 7)
            return event
    body = Swapped()
    body.bag[1] = slot(1, 'dirt', 10)
    result = ContainerTransactions(body).transfer_item(CHEST_B, item='dirt', count=13, direction='bot_to_container')
    assert result.reason == 'transfer_unverified'
    assert len(body.actions) == 1


def test_container_program_sees_counts_and_slots_and_verified_partial_transfer():
    from minebot.app.body_capability_tools import _read_container_tool, _transfer_container_tool
    from minebot.app.body_program import Result
    from minebot.app.runner import _model_tool_payload

    body = Boxes()
    body.boxes[CHEST_A] = [slot(i, "copper_ingot", 64) if i < 8 else slot(i) for i in range(27)]
    read = _read_container_tool(body)
    take = _transfer_container_tool(ContainerTransactions(body))

    def project(tool, raw):
        shown = _model_tool_payload(tool.name, raw, trace_ref="test", projector=tool.projector)
        return Result.from_read(tool.name, shown, raw)

    r = project(read, read.callable({"pos": list(CHEST_A)}).to_payload())
    assert r.complete and r.get("total_slots") == 27 and len(r.get("slots")) == 27
    assert r.report()["counts"] == {"copper_ingot": 512}
    assert r.get("counts").get("minecraft:copper_ingot") == 512
    assert "slots" not in r.report()
    body.bag = [slot(i, "stone", 64) for i in range(34)] + [slot(34), slot(35)]
    raw = take.callable({"pos": list(CHEST_A), "item": "copper_ingot", "count": 512,
                         "direction": "container_to_bot"}).to_payload()
    t = project(take, raw)
    assert not t.ok and t.reason == "partial"
    assert t.report()["moved_count"] == 128 and t.report()["remaining_count"] == 384
    assert t.report()["verified"] and t.report()["bag_count"] == 128 and t.report()["container_count"] == 384
    assert t.report()["more_fit_now"] == 0
    raw["metrics"]["settlements"][-1]["complete"] = False
    u = project(take, raw).report()
    assert not u["verified"] and "container_count" not in u and "bag_count" not in u
    assert "more_fit_now" not in u
    body.bag = [slot(i) for i in range(36)]
    small = take.callable({"pos": list(CHEST_A), "item": "copper_ingot", "count": 36,
                           "direction": "container_to_bot"}).to_payload()
    shown = project(take, small).report()
    assert shown["remaining_count"] == 0 and shown["more_fit_now"] == 348


def test_read_container_reports_menu_size_across_pages_and_marks_unknown_contents():
    from minebot.app.body_capability_tools import _read_container_tool
    from minebot.app.body_program import Result
    from minebot.app.runner import _model_tool_payload

    def page(start, size, n=12):
        rows = [slot(i, "copper_ingot", 64) for i in range(start, min(start + n, size))]
        nxt = start + len(rows) if start + len(rows) < size else None
        sample = perception("container", rows, complete=nxt is None, next_start=nxt)
        return replace(sample, data={**sample.data, "start": start, "totalSlots": size})

    def read(pages, expected):
        tool = _read_container_tool(FakeContainerBody(pages, []))
        raw = tool.callable({"pos": list(CHEST_A), "total_slots": expected}).to_payload()
        shown = _model_tool_payload(tool.name, raw, trace_ref="test", projector=tool.projector)
        return Result.from_read(tool.name, shown, raw)

    for size, expected in ((54, 27), (27, 54)):
        r = read([page(i, size) for i in range(0, size, 12)], expected)
        assert r.ok and r.complete and r.get("total_slots") == size
        assert r.get("counts") == {"copper_ingot": 64 * size}
        assert len(r.get("slots")) == size
    missed = perception("container", [], ok=False)
    failed = read([missed], 27)
    assert not failed.ok and failed.complete is False and "counts" not in failed
    partial = read([page(0, 27), missed], 27)
    assert not partial.ok and partial.complete is False
    assert partial.report()["counts"] == {"copper_ingot": 768}
