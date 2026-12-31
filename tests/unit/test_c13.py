"""An irreversible action with an unknown outcome cannot be repeated safely.

A step that moves items, places a block or eats goes on after a stop only on what its own dispatches are known to have
done: each dispatch is known by its transaction's end and the native receipts it reported. A dispatch whose result
frame was lost, whose transaction raised, or that never ends within SAMPLE_WAIT_S tells the step effect_unknown and
nothing is sent again; unknown control keeps writes out. The step's result is delivered once: evidence that comes
after it is kept with that delivery and changes nothing. A family with no receipt (craft) is never verified.
"""
import asyncio
import time
from types import SimpleNamespace

from minebot.app import commit_next
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app.reflex_tools import ReflexManager
from minebot.brain.registry import RegisteredTool, ToolSidecar
from tests.unit.test_body_program_manager import _handoff, _program_runtime, _programs
from tools.check_trace_invariants import check_effect, check_handoff, check_quantity

IRON = "raw_iron"
CHEST = [1, 64, 1]
CELL = [3, 64, 3]
OVERWORLD = "minecraft:overworld"
RESUMED = {"choice": "flee", "tool": "move_away", "then": "resume"}
TOOLS = {"consume_item": (None, {"item": {"type": "string"}}),
         "place_block": (None, {"pos": {"type": "array"}, "block_type": {"type": "string"}}),
         "take_items": (None, {"items": {"type": "object"}}),
         "craft_item": ("additional", {"item": {"type": "string"}, "count": {"type": "integer"}})}


def _schema(properties):
    return {"type": "object", "properties": properties, "additionalProperties": False}


def _repeat(settlement=None):
    out = _handoff("repeat", default_action=RESUMED)
    out["metrics"]["direct_call_handoff"]["settlement"] = settlement or {"settled": True, "native_stopped": True}
    return out


def _started(runtime, call, dispatch, dimension=OVERWORLD):
    """What the runner records as a dispatch's transaction starts."""
    started = getattr(runtime.work_records, "dispatched", None)
    if started is not None:
        started(call, dispatch, dimension=dimension)


def _ended(runtime, call, dispatch, returned=True):
    """What the runner records as the transaction returns (or raises)."""
    ended = getattr(runtime.work_records, "ended", None)
    if ended is not None:
        ended(call, dispatch, returned=returned)


def _receipt(runtime, call, event, **facts):
    """A native receipt as the runner passes it on: its trace row, then the dispatch's account."""
    runtime.trace.emit(event, tool_call_id=call, **facts)
    try:
        runtime.work_records.receipt(call, facts, event=event)
    except TypeError:
        runtime.work_records.receipt(call, facts)


def _landed(runtime, call, tool, arguments):
    """A dispatch that did all it asked, with its receipt."""
    if tool == "take_items":
        for item, n in arguments["items"].items():
            _receipt(runtime, call, "storage_settled", pos=CHEST, item=item, direction="container_to_bot",
                     requested=n, moved=n, complete=True, snapshot_seq=1)
    elif tool == "consume_item":
        _receipt(runtime, call, "consume_settled", item=arguments["item"], requested=1, landed=True, complete=True)
    elif tool == "place_block":
        _receipt(runtime, call, "place_settled", target=arguments["pos"], block_type=arguments["block_type"],
                 landed=True, complete=True)


def _runtime(tmp_path, steps):
    """The stand-in runtime with the effect tools; steps[i](runtime, tool, arguments, call, dispatch) answers the
    i-th dispatch. A dispatch with no step does all it asks, with its receipt, and returns."""
    runtime, facts, _calls, _stops = _program_runtime(tmp_path)
    for name, (mode, properties) in TOOLS.items():
        runtime.registry.register(RegisteredTool(name, name, _schema(properties), lambda _params: None, ToolSidecar(
            name, mutating=True, timeout_s=60.0, inventory_count=mode)))
    runtime.body.get_reflex_facts = lambda: {"health": 20.0, "position": [0.5, 64, 0.5], "dimension": OVERWORLD,
                                             "inventory_counts": {}, "inventory_complete": True,
                                             "sampled_at_ms": time.time() * 1000}
    sent, late = [], []

    async def run_tool(tool, _callback, _tool, arguments, *_args, **kwargs):
        call = kwargs.get("tool_call_id")
        sent.append((tool.name, dict(arguments)))
        dispatch = f"d{len(sent)}"
        _started(runtime, call, dispatch)
        step = steps[len(sent) - 1] if len(sent) <= len(steps) else None
        if step is not None:
            return await step(runtime, tool.name, arguments, call, dispatch, late)
        _landed(runtime, call, tool.name, arguments)
        _ended(runtime, call, dispatch)
        return {"success": True, "reason": "completed", "metrics": {}}

    runtime.run_tool = run_tool
    return runtime, facts, sent, late


def _rows(runtime):
    return [{"event": name, **payload} for name, payload in runtime.trace.events]


def _handbacks(runtime):
    return [row for row in _rows(runtime) if row["event"] == "handback"]


async def _until(predicate, limit=3.0):
    async with asyncio.timeout(limit):
        while not predicate():
            await asyncio.sleep(0.005)


async def _agent(runtime, facts, code, late=()):
    manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    manager.agent_program(code, "work")
    await _until(lambda: _programs(facts))
    await manager.close()
    for task in late:
        await task
    return _programs(facts)[0]


CALLS = {"consume": "consume_item(item='bread')", "place": f"place_block(pos={CELL}, block_type='cobblestone')",
         "container": f"take_items(items={{'{IRON}': 12}})", "craft": "craft_item(item='stick', count=4)"}


def _program(family):
    return f"r = {CALLS[family]}\nreport(ok=r.ok, why=r.reason)"


def _lost(runtime, tool, arguments, call, dispatch, _late):
    """Protection stopped the dispatch, and its result frame was lost: a receipted family's transaction returned with
    a receipt that is not complete; a container's transaction raised before its receipt; craft has none."""
    if tool == "consume_item":
        _receipt(runtime, call, "consume_settled", item=arguments["item"], requested=1, landed=None, complete=False)
    elif tool == "place_block":
        _receipt(runtime, call, "place_settled", target=arguments["pos"], block_type="cobblestone", landed=None,
                 complete=False)
    _ended(runtime, call, dispatch, returned=tool != "take_items")
    runtime.body_control.settle()


def _direct(runtime, tool, params, settlement):
    """A direct Agent call protection handed back, as CallSupervisor holds it."""
    runtime.reflex_manager = ReflexManager(runtime)
    record = {"call_id": "call-1", "tool": tool, "params": dict(params), "started_at": time.monotonic()}
    runtime.direct_call_handoffs = {"call-1": {"settlement": settlement}}
    supervisor = SimpleNamespace(runtime=runtime, current=record, _dead=False)
    return supervisor, record


def test_lost_receipt_never_replays_non_idempotent_step(tmp_path):
    """Per family: protection stopped the step and its result frame was lost. The step is not sent again: it is told
    effect_unknown at once (its transaction ended, nothing more will come). Craft, with no receipt, is never
    verified and not sent again either. A direct Agent call goes by the same decision."""
    for family in ("consume", "place", "container", "craft"):
        async def stopped(runtime, tool, arguments, call, dispatch, late):
            _lost(runtime, tool, arguments, call, dispatch, late)
            return _repeat()

        runtime, facts, sent, _late = _runtime(tmp_path / family, [stopped])
        fact = asyncio.run(_agent(runtime, facts, _program(family)))
        assert len(sent) == 1, family
        assert fact["program"]["reports"] == [{"line": 2, "ok": False, "why": "effect_unknown"}], family
        [row] = _handbacks(runtime)
        assert (row["kind"], row["reason"]) == ("deny", "effect_unknown") and row["waited_s"] < 0.2, family
        assert row["effect"]["state"] == "unknown" and row["delivery_id"], family
        assert check_effect(_rows(runtime))["violations"] == 0, family

    runtime, _facts, sent, _late = _runtime(tmp_path / "direct", [])
    _started(runtime, "call-1", "d1")
    _receipt(runtime, "call-1", "consume_settled", item="bread", requested=1, landed=None, complete=False)
    _ended(runtime, "call-1", "d1")
    supervisor, record = _direct(runtime, "consume_item", {"item": "bread"}, {"settled": True, "native_stopped": True})
    # Decision choosing to run it again on the result frame goes by the same decision: the effect was lost.
    assert CallSupervisor._effect_lost(supervisor, record)
    again, result, _timeout = asyncio.run(CallSupervisor._handed_back(supervisor, record, {"success": False}, 30.0))
    assert not again and result["reason"] == "effect_unknown" and not sent


def test_unknown_control_blocks_new_write(tmp_path, monkeypatch):
    """The stop's receipt said control is unknown, or never came: the handed-back step writes nothing more, a program's
    and a direct call's alike; each is told control_unknown within SAMPLE_WAIT_S, and the Body stays quarantined:
    a new claim is refused until the native stop is confirmed (recovery)."""
    monkeypatch.setattr(commit_next, "SAMPLE_WAIT_S", 0.3, raising=False)

    async def unknown(runtime, _tool, _arguments, call, dispatch, _late):
        _ended(runtime, call, dispatch)
        runtime.body_control.mark_unknown()
        return _repeat({"settled": False, "native_stopped": False, "control_unknown": True})

    runtime, facts, sent, _late = _runtime(tmp_path / "program", [unknown])
    fact = asyncio.run(_agent(runtime, facts, _program("consume")))
    assert len(sent) == 1
    assert fact["program"]["reports"] == [{"line": 2, "ok": False, "why": "control_unknown"}]
    assert runtime.body_control.unsettled

    for name, settlement in (("receipt_unknown", {"settled": False, "native_stopped": False, "control_unknown": True}),
                             ("receipt_never", None)):
        runtime, _facts, sent, _late = _runtime(tmp_path / name, [])
        runtime.body_control.mark_unknown()
        supervisor, record = _direct(runtime, "consume_item", {"item": "bread"}, settlement)
        began = time.monotonic()
        again, result, _timeout = asyncio.run(CallSupervisor._handed_back(supervisor, record, {"success": False}, 30))
        assert not again and result["reason"] == "control_unknown" and not sent, name
        assert time.monotonic() - began < 0.3 + 0.5, name
        # Still quarantined: BodyControl.claim refuses every claim (body_control_unknown) until recovery confirms the
        # native stop (runner.settle_unknown_control).
        assert runtime.body_control.snapshot().stop_state == "unknown", name


def test_late_ack_only_enriches_evidence(tmp_path, monkeypatch):
    """The stopped dispatch's transaction is still out when the step comes back: the hand-back waits at most
    SAMPLE_WAIT_S, then tells the step effect_unknown, once. Its receipt (5 moved) and its end come after: they are
    kept with that delivery as evidence, the step is not sent again and its result stays as delivered."""
    monkeypatch.setattr(commit_next, "SAMPLE_WAIT_S", 0.3, raising=False)

    async def held(runtime, tool, arguments, call, dispatch, late):
        async def ack_later():
            await asyncio.sleep(0.5)
            _receipt(runtime, call, "storage_settled", pos=CHEST, item=IRON, direction="container_to_bot",
                     requested=12, moved=5, complete=True, snapshot_seq=1)
            _ended(runtime, call, dispatch)
        late.append(asyncio.create_task(ack_later()))
        runtime.body_control.settle()
        return _repeat()

    runtime, facts, sent, late = _runtime(tmp_path, [held])
    fact = asyncio.run(_agent(runtime, facts, _program("container"), late))
    assert [tool for tool, _ in sent] == ["take_items"]
    assert fact["program"]["reports"] == [{"line": 2, "ok": False, "why": "effect_unknown"}]
    [row] = _handbacks(runtime)
    assert (row["kind"], row["reason"]) == ("deny", "effect_unknown") and 0.3 <= row["waited_s"] < 0.8
    assert row["effect"]["state"] == "running"
    evidence = [r for r in _rows(runtime) if r["event"] == "effect_evidence"]
    assert len(evidence) == 2 and all(r["late"] and r["delivery_id"] == row["delivery_id"] for r in evidence)
    assert runtime.work_records.delivery(row["sid"]) == {"delivery_id": row["delivery_id"], "kind": "deny",
                                                         "reason": "effect_unknown"}
    report = check_effect(_rows(runtime))
    assert report["violations"] == 0 and report["counts"]["I7_effect_late"] == {"pass": 2}
    assert check_quantity(_rows(runtime))["violations"] == 0


def test_borrow_expired_during_container_effect(tmp_path, monkeypatch):
    """P's free wait lent the Body to the item B, whose step takes iron from a chest. E stopped it mid-transfer, and
    its transaction's end was lost; while E ran, P's wait came due. At E's end P takes the Body back and goes on;
    B, handed back, parks, and when it goes on the transfer is not sent again: its effect is unknown, so B is told
    effect_unknown and goes on from there."""
    import minebot.app.reflex_tools as reflex_tools
    from tests.unit.test_c07 import WOOD, _idle_body, _SlowDecision

    monkeypatch.setattr(commit_next, "SAMPLE_WAIT_S", 0.3, raising=False)
    first = {**WOOD, "id": "first", "program": {"code": "step(x=1)\nwait(60)\nstep(x=2)", "timeout_s": 120}}
    take = f"r = take_items(items={{'{IRON}': 12}})\nstep(x=4 if r.reason == 'effect_unknown' else 5)"
    second = {**WOOD, "id": "second", "program": {"code": take, "timeout_s": 120}}
    runtime, calls, _ = _idle_body(tmp_path, _SlowDecision(0.01, "need_first"), items=(first, second))
    runtime.registry.register(RegisteredTool("take_items", "take", _schema(TOOLS["take_items"][1]), lambda _params: None,
                                             ToolSidecar("take_items", mutating=True, timeout_s=60.0)))
    stamp = [time.monotonic()]
    monkeypatch.setattr(reflex_tools, "time", SimpleNamespace(time=time.time, monotonic=lambda: stamp[0]))
    episode = [None]
    e_over = asyncio.Event()

    async def never_yields(_waiting):
        return False

    runtime.body_loop = SimpleNamespace(protection_episode=lambda: episode[0], protection_yields=never_yields)
    run_tool = runtime.run_tool
    acts, takes = [], []

    async def taken_by_e(tool, callback, _tool, arguments, *args, **kwargs):
        if tool.name != "take_items":
            return await run_tool(tool, callback, _tool, arguments, *args, **kwargs)
        takes.append(dict(arguments))
        call = kwargs.get("tool_call_id")
        _started(runtime, call, f"take-{len(takes)}")
        if len(takes) > 1:
            _landed(runtime, call, "take_items", arguments)
            _ended(runtime, call, f"take-{len(takes)}")
            return {"success": True, "reason": "completed", "metrics": {}}
        # E stops the transfer and acts inside its call; the transfer's end never comes back.
        act = asyncio.create_task(e_over.wait())
        acts.append(act)
        episode[0] = ((act,), {"choice": "flee"})
        await act
        runtime.body_control.settle()
        return _repeat()

    runtime.run_tool = taken_by_e

    def waits():
        return [row for row in runtime.trace.events if row["event"] == "body_program_wait"]

    async def scenario():
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.start_project(first)
            await _until(waits)
            deadline = waits()[0]["deadline"]
            assert manager.start_project(second)
            await _until(lambda: acts)
            stamp[0] = deadline + 1
            manager.poke_waits()
            await asyncio.sleep(0.15)
            e_over.set()
            await _until(acts[0].done)
            episode[0] = None
            manager.protection_ended(None)
            await _until(lambda: [call["x"] for call in calls].count(4) + [call["x"] for call in calls].count(5) == 1)
        finally:
            e_over.set()
            await manager.close()

    asyncio.run(scenario())
    assert len(takes) == 1
    xs = [call["x"] for call in calls if call["x"] is not None]
    assert xs == [1, 2, 4] and calls[1]["owned"]
    rows = [row for row in runtime.trace.events if row["event"] == "handback"]
    assert [(row["kind"], row["reason"]) for row in rows] == [("none", "loan_ended"), ("deny", "effect_unknown")]
    assert check_effect(rows)["violations"] == 0


def test_effect_receipt_that_never_comes_is_told_within_bound(tmp_path, monkeypatch):
    """Liveness: the stopped dispatch's transaction never ends and no receipt ever comes. The step is told
    effect_unknown within SAMPLE_WAIT_S, nothing is sent again, and the Body is never left held or frozen."""
    monkeypatch.setattr(commit_next, "SAMPLE_WAIT_S", 0.3, raising=False)

    async def never(runtime, _tool, _arguments, _call, _dispatch, _late):
        runtime.body_control.settle()
        return _repeat()

    for family in ("consume", "place", "container"):
        runtime, facts, sent, _late = _runtime(tmp_path / family, [never])
        began = time.monotonic()
        fact = asyncio.run(_agent(runtime, facts, _program(family)))
        assert time.monotonic() - began < 2.0 and len(sent) == 1, family
        assert fact["program"]["reports"] == [{"line": 2, "ok": False, "why": "effect_unknown"}], family
        [row] = _handbacks(runtime)
        assert row["kind"] == "deny" and 0.3 <= row["waited_s"] < 0.8, family
        assert not runtime.body_control.unsettled, family
        handoff = check_handoff(_rows(runtime))
        assert handoff["violations"] == 0 and handoff["body_frozen_s"] == 0, family


def test_known_effect_goes_on_by_its_receipt(tmp_path):
    """A receipt that is in decides: a block placed or an item eaten before the stop settles the step delivered with
    no second dispatch; one the stop cut short before it landed is sent once more. On frozen inputs, a dispatch sent
    in another dimension than the Body is in now is told context_changed, and unknown control comes first."""
    def scenario(name, family, landed):
        async def stopped(runtime, tool, arguments, call, dispatch, _late):
            event = {"consume_item": "consume_settled", "place_block": "place_settled"}[tool]
            _receipt(runtime, call, event, landed=landed, complete=True)
            _ended(runtime, call, dispatch)
            runtime.body_control.settle()
            return _repeat()
        runtime, facts, sent, _late = _runtime(tmp_path / name, [stopped])
        return asyncio.run(_agent(runtime, facts, _program(family))), sent, runtime

    for family in ("consume", "place"):
        fact, sent, runtime = scenario(f"{family}-landed", family, True)
        assert len(sent) == 1 and fact["program"]["reports"][0] == {"line": 2, "ok": True, "why": "delivered"}
        fact, sent, runtime = scenario(f"{family}-cut", family, False)
        assert len(sent) == 2 and fact["program"]["reports"][0]["ok"] is True
        assert check_effect(_rows(runtime))["violations"] == 0

    from dataclasses import replace
    here = commit_next.Sample((0, 64, 0), "minecraft:the_nether", 10.0, 1)
    base = commit_next.Handback(None, 1, None, True, None, None, here,
                                effect=commit_next.Effect("place", dimensions=(OVERWORLD,)))
    assert commit_next.hand_back(base, 0).payload() == {"kind": "deny", "reason": "context_changed"}
    assert commit_next.hand_back(replace(base, stopped=None), 0).reason == "control_unknown"
    assert commit_next.hand_back(replace(base, effect=commit_next.Effect("place", running=True)), 0).reason == \
        "effect_unreceipted"


def test_k_effect_clauses():
    """K on effect rows: sending again on an unknown or running effect, settling a family with no receipt as
    delivered, a second delivery of a step, and evidence naming no delivery made before it are each a violation."""
    ok = {"event": "handback", "tool": "place_block", "kind": "redispatch", "sid": "s1",
          "effect": {"family": "place", "state": "open"}}
    rows = [ok,
            {**ok, "sid": "s2", "effect": {"family": "place", "state": "unknown"}},
            {**ok, "sid": "s3", "tool": "craft_item", "kind": "settle", "reason": "delivered",
             "effect": {"family": "craft", "state": "unknown"}},
            {**ok, "sid": "s4", "kind": "deny", "reason": "effect_unknown", "delivery_id": "s4:delivered"},
            {"event": "effect_evidence", "sid": "s4", "delivery_id": "s4:delivered", "late": True},
            {**ok, "sid": "s4", "kind": "redispatch"},
            {"event": "effect_evidence", "sid": "s5", "delivery_id": "s5:delivered", "late": True}]
    report = check_effect(rows)
    bad = sorted((r["assertion"], r["sid"]) for r in report["results"] if r["verdict"] == "violation")
    assert bad == sorted([("I7_effect_known", "s2"), ("I7_effect_known", "s3"), ("I7_effect_once", "s4"),
                          ("I7_effect_late", "s5")])
