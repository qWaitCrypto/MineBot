"""Resumed collection fills the remaining inventory gap.

A counted step handed back is sized again by two different accounts (commit_next.fill). A total (the count the bag
must hold, from a total tool or the measure of the item the step serves) is read again from a new inventory, whoever
filled it. An increment (what the step moves itself) is credited only with the receipts its own dispatches returned,
so a fill by another is never this step's work and what it already moved is not moved again. A bag another filled
says the goal holds, not that the step succeeded. A sample or receipt that never comes ends the step with a result.
"""
import asyncio
import time

from minebot.app import commit_next
from minebot.app.reflex_tools import ReflexManager
from minebot.brain.registry import RegisteredTool, ToolSidecar
from tests.unit.test_body_program_manager import _handoff, _program_runtime, _programs
from tools.check_trace_invariants import check_quantity

IRON = "raw_iron"
CHEST = [1, 64, 1]
RESUMED = {"choice": "flee", "tool": "move_away", "then": "resume"}


def _repeat():
    out = _handoff("repeat", default_action=RESUMED)
    out["metrics"]["direct_call_handoff"]["settlement"] = {"settled": True, "native_stopped": True}
    return out


class _Bag:
    """The Body's bag on each read, stamped while the client reports, frozen when not."""

    def __init__(self):
        self.items, self.reporting, self.at = {IRON: 0}, True, time.time() * 1000

    def facts(self):
        if self.reporting:
            self.at = max(self.at + 1, time.time() * 1000)
        return {"health": 20.0, "position": [0.5, 64, 0.5], "dimension": "minecraft:overworld",
                "inventory_counts": dict(self.items), "inventory_complete": True, "sampled_at_ms": self.at}


def _receive(runtime, call, moved, *, seq, complete=True):
    """A storage receipt as the runner passes it on: its trace row, then the dispatch's account."""
    receipt = {"pos": CHEST, "item": IRON, "direction": "container_to_bot", "requested": moved, "moved": moved,
               "complete": complete, "snapshot_seq": seq}
    runtime.trace.emit("storage_settled", tool_call_id=call, tool="take_items", **receipt)
    runtime.work_records.receipt(call, receipt)


def _runtime(tmp_path, steps):
    """take_items on a stand-in runtime; steps[i](runtime, bag, asked, call) answers the i-th dispatch. A dispatch
    with no step takes all it asks, with its receipt."""
    runtime, facts, _calls, _stops = _program_runtime(tmp_path)
    runtime.registry.register(RegisteredTool(
        "take_items", "Take items from storage.", {"type": "object", "properties": {"items": {"type": "object"}},
                                                   "required": ["items"], "additionalProperties": False},
        lambda _params: None, ToolSidecar("take_items", mutating=True, timeout_s=60.0)))
    bag = _Bag()
    runtime.body.get_reflex_facts = bag.facts
    sent = []

    async def run_tool(tool, _callback, _tool, arguments, *_args, **kwargs):
        asked = dict(arguments.get("items") or {})
        call = kwargs.get("tool_call_id")
        sent.append(asked.get(IRON) if tool.name == "take_items" else f"{tool.name}{arguments.get('x')}")
        step = steps[len(sent) - 1] if len(sent) <= len(steps) else None
        if step is not None:
            return await step(runtime, bag, asked, call)
        bag.items[IRON] += asked.get(IRON, 0)
        _receive(runtime, call, asked.get(IRON, 0), seq=len(sent) * 10)
        return {"success": True, "reason": "completed", "metrics": {}}

    runtime.run_tool = run_tool
    return runtime, facts, sent, bag


def _stopped(moved, *, filled_to=None, receipt=True):
    """A dispatch protection stops after it moved some (with its receipt, or with none) while another fills the bag."""
    async def step(runtime, bag, _asked, call):
        bag.items[IRON] += moved
        if receipt:
            _receive(runtime, call, moved, seq=1)
        if filled_to is not None:
            bag.items[IRON] = filled_to
        runtime.body_control.settle()
        return _repeat()
    return step


def _rows(runtime):
    return [{"event": name, **payload} for name, payload in runtime.trace.events]


def _handbacks(runtime):
    return [row for row in _rows(runtime) if row["event"] == "handback"]


async def _until(predicate, limit=3.0):
    async with asyncio.timeout(limit):
        while not predicate():
            await asyncio.sleep(0.005)


TAKE = f"r = take_items(items={{'{IRON}': 12}})\nreport(ok=r.ok, why=r.reason)"


async def _agent(runtime, facts, code):
    manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    manager.agent_program(code, "take iron")
    await _until(lambda: _programs(facts))
    await manager.close()
    return _programs(facts)[0]


async def _item(runtime, code):
    """A ladder item with a bag measure of 12 iron whose program is code; until its record ends."""
    item = {"id": "iron", "intent": "12 iron", "status": "active", "measure": {"count": IRON, "target": 12},
            "program": {"code": code}}
    runtime.life_store.update_project("upsert", item, expected_revision=0, reason="test")
    manager = runtime.reflex_manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    manager.start_project(item)
    await _until(lambda: runtime.work_records.current is not None)
    rid = runtime.work_records.current.id
    await _until(lambda: runtime.work_records.terminal(rid) is not None and not manager.project_running())
    await manager.close()
    return runtime.work_records.terminal(rid)


def test_total_goal_recomputes_gap_from_new_inventory(tmp_path):
    """The item needs 12 iron; its step took 5 before protection stopped it, and meanwhile another filled the bag to 9.
    Handed back, the step is sized on a bag read after the stop: it takes the 3 the total lacks, not 12 again, nor
    the 7 its own receipts leave of its ask. The bag ends at 12 and the item settles on its measure."""
    runtime, _facts, sent, bag = _runtime(tmp_path, [_stopped(5, filled_to=9)])
    end = asyncio.run(_item(runtime, f"take_items(items={{'{IRON}': 12}})"))
    assert sent == [12, 3] and bag.items[IRON] == 12
    [row] = _handbacks(runtime)
    assert row["kind"] == "redispatch" and row["quantity"]["send"] == {IRON: 3}
    assert row["quantity"]["have"] == {IRON: 9} and row["quantity"]["credited"] == {IRON: 5}
    assert row["sample_version"] > row["barrier"]
    assert end.verdict == "proven"
    assert check_quantity(_rows(runtime))["violations"] == 0


def test_increment_only_credits_linked_receipts(tmp_path):
    """No total: the step asked to take 12. It took 5 (its receipt) before the stop; another put 4 more in the bag.
    Only its own receipt counts: it takes the 7 left, so the 4 another gave are not its work. No sample is waited for."""
    runtime, facts, sent, bag = _runtime(tmp_path, [_stopped(5, filled_to=9)])
    fact = asyncio.run(_agent(runtime, facts, TAKE))
    assert sent == [12, 7] and bag.items[IRON] == 16
    assert fact["program"]["reports"] == [{"line": 2, "ok": True, "why": "completed"}]
    [row] = _handbacks(runtime)
    assert row["quantity"]["credited"] == {IRON: 5} and row["quantity"]["send"] == {IRON: 7}
    assert row["quantity"]["have"] is None and row["barrier"] is None
    assert check_quantity(_rows(runtime))["violations"] == 0


def test_external_fill_does_not_prove_interrupted_step(tmp_path):
    """Another filled the bag to 12 while protection held the step. An increment step is still owed what its own
    receipts did not move, and is sent for it; a step serving a total of 12 is not sent again, and is told the goal
    holds, which is no success of its own: the item settles on its measure, not on the step."""
    runtime, facts, sent, _bag = _runtime(tmp_path / "increment", [_stopped(5, filled_to=12)])
    fact = asyncio.run(_agent(runtime, facts, TAKE))
    assert sent == [12, 7]
    [row] = _handbacks(runtime)
    assert row["kind"] == "redispatch" and row["quantity"]["send"] == {IRON: 7}

    runtime, _facts, sent, bag = _runtime(tmp_path / "total", [_stopped(5, filled_to=12)])
    end = asyncio.run(_item(runtime, f"r = take_items(items={{'{IRON}': 12}})\nstep(1 if r.ok else 2)"))
    assert sent == [12, "step2"] and bag.items[IRON] == 12
    [row] = _handbacks(runtime)
    assert (row["kind"], row["reason"]) == ("settle", "goal_already_holds")
    assert end.verdict == "proven"
    assert check_quantity(_rows(runtime))["violations"] == 0


def test_late_settlement_does_not_close_twice(tmp_path):
    """The first step took its 4, the receipt of its last 2 arriving only while the second step ran; the second took
    1 before protection stopped it, and its receipt was read twice. The late receipt stays the first step's: it is
    neither credited to the second nor closes the first again; the repeat counts once. The second takes the 3 it is
    owed, each step's result is delivered once and the run's record ends once."""
    async def first(runtime, bag, _asked, call):
        bag.items[IRON] += 4
        _receive(runtime, call, 2, seq=1)
        runtime.first_call = call
        return {"success": True, "reason": "completed", "metrics": {}}

    async def second(runtime, bag, _asked, call):
        _receive(runtime, runtime.first_call, 2, seq=2)
        bag.items[IRON] += 1
        _receive(runtime, call, 1, seq=3)
        _receive(runtime, call, 1, seq=3)
        runtime.body_control.settle()
        return _repeat()

    code = (f"a = take_items(items={{'{IRON}': 4}})\nb = take_items(items={{'{IRON}': 4}})\n"
            "report(a=a.ok, b=b.ok, why=b.reason)")
    runtime, facts, sent, bag = _runtime(tmp_path, [first, second])
    fact = asyncio.run(_agent(runtime, facts, code))
    assert sent == [4, 4, 3] and bag.items[IRON] == 8
    assert fact["program"]["reports"] == [{"line": 3, "a": True, "b": True, "why": "completed"}]
    [row] = _handbacks(runtime)
    assert row["quantity"]["credited"] == {IRON: 1} and row["quantity"]["receipts"] == 1
    terminals = [row for row in _rows(runtime) if row["event"] == "work_record" and row.get("transition") == "terminal"]
    assert len(terminals) == 1
    report = check_quantity(_rows(runtime))
    assert report["violations"] == 0 and report["counts"]["I7_quantity_once"] == {"pass": 1}


def test_counted_handback_without_sample_or_receipt_is_told_not_held(tmp_path, monkeypatch):
    """Every wait of a counted hand-back has an exit. A total step whose client stops reporting and whose stopped
    dispatch's receipt never comes is told inventory_unverified within SAMPLE_WAIT_S; an increment step whose receipt
    came back unverified is told transfer_unverified at once. Neither is sent again."""
    monkeypatch.setattr(commit_next, "SAMPLE_WAIT_S", 0.3, raising=False)

    async def frozen(runtime, bag, _asked, _call):
        bag.items[IRON] += 5
        bag.reporting = False
        runtime.body_control.settle()
        return _repeat()

    runtime, _facts, sent, _bag = _runtime(tmp_path / "total", [frozen])
    began = time.monotonic()
    asyncio.run(_item(runtime, f"take_items(items={{'{IRON}': 12}})"))
    assert time.monotonic() - began < 2.0 and sent == [12]
    [row] = _handbacks(runtime)
    assert (row["kind"], row["reason"]) == ("deny", "inventory_unverified") and 0.3 <= row["waited_s"] < 0.8

    async def unverified(runtime, bag, _asked, call):
        bag.items[IRON] += 5
        _receive(runtime, call, 5, seq=1, complete=False)
        runtime.body_control.settle()
        return _repeat()

    runtime, facts, sent, _bag = _runtime(tmp_path / "increment", [unverified])
    fact = asyncio.run(_agent(runtime, facts, TAKE))
    assert sent == [12]
    assert fact["program"]["reports"] == [{"line": 2, "ok": False, "why": "transfer_unverified"}]
    [row] = _handbacks(runtime)
    assert row["kind"] == "deny" and row["waited_s"] < 0.2


def test_fill_sizes_each_count_on_its_own_account():
    """fill on frozen inputs: receipts settle an increment as delivered; a bag another filled settles a total as held,
    never delivered; the least of what receipts leave and the total lacks is sent; a total with no whole bag, or an
    increment whose receipts are unverified with no total, is denied."""
    take = {"items": {f"minecraft:{IRON}": 12}}
    inc = commit_next.counts_of("take_items", take, None, None)
    tot = commit_next.counts_of("take_items", take, None, {"count": IRON, "target": 12})
    fill = commit_next.fill
    assert fill("take_items", take, inc, got={IRON: 12}, have=None)[0].reason == "delivered"
    assert fill("take_items", take, tot, got={IRON: 5}, have={IRON: 12})[0].reason == "goal_already_holds"
    sized, row = fill("take_items", take, tot, got={IRON: 5}, have={IRON: 9})
    assert sized.arguments == {"items": {f"minecraft:{IRON}": 3}} and row["send"] == {IRON: 3}
    assert fill("take_items", take, inc, got={IRON: 5}, have=None)[0].arguments == {"items": {f"minecraft:{IRON}": 7}}
    assert fill("take_items", take, tot, got={IRON: 5}, have=None)[0].reason == "inventory_unverified"
    assert fill("take_items", take, inc, got={IRON: None}, have=None)[0].reason == "transfer_unverified"
    collect = commit_next.counts_of("collect_resource", {"item": IRON, "count": 12}, "total", None)
    assert fill("collect_resource", {"item": IRON, "count": 12}, collect, got={}, have={IRON: 9})[0].arguments == {
        "item": IRON, "count": 12}
    assert commit_next.counts_of("craft_item", {"item": "stick", "count": 4}, "additional", None) == ()


def test_k_quantity_clauses():
    """K on quantity rows: crediting more than the step's own receipts moved, sending more than its account leaves,
    settling delivered on another's fill, and a hand-back after its step was closed are each a violation."""
    receipt = {"event": "storage_settled", "tool_call_id": "plan-s1", "pos": CHEST, "item": IRON,
               "direction": "container_to_bot", "requested": 5, "moved": 5, "complete": True, "snapshot_seq": 1}
    q = {"counts": [[IRON, 12, 12, True]], "credited": {IRON: 5}, "have": {IRON: 9}, "send": {IRON: 3},
         "dispatches": ["s1"], "receipts": 1}
    ok = {"event": "handback", "kind": "redispatch", "sid": "s1", "quantity": q}
    rows = [receipt, receipt, ok,
            {**ok, "sid": "s2", "quantity": {**q, "dispatches": ["s2"]}},
            {**ok, "sid": "s3", "quantity": {**q, "dispatches": ["s3"], "credited": {IRON: 0}, "send": {IRON: 9}}},
            {**ok, "sid": "s4", "kind": "settle", "reason": "delivered",
             "quantity": {**q, "dispatches": ["s4"], "credited": {IRON: 0}}},
            {**ok, "kind": "settle", "reason": "goal_already_holds"},
            {**ok}]
    report = check_quantity(rows)
    bad = sorted((r["assertion"], r["sid"]) for r in report["results"] if r["verdict"] == "violation")
    assert bad == sorted([("I7_quantity_linked", "s2"), ("I7_quantity_bounded", "s3"),
                          ("I7_quantity_not_proof", "s4"), ("I7_quantity_once", "s1")])
