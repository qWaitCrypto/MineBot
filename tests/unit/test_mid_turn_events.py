"""Events that arrive during a tool call reach the Agent as their own input item after that call's outputs,
not inside a tool's result: the result says only what the tool did."""
from types import SimpleNamespace

from minebot.app.runner import AgentRuntime, _with_events
from minebot.brain.context import HARNESS_FACT_PREFIX


def _out(call_id):
    return {"type": "function_call_output", "call_id": call_id, "output": "{}"}


def test_events_go_after_the_block_of_tool_outputs_the_same_way_every_time():
    runtime = SimpleNamespace(events_after_call={"b": "a need's gap grew"})
    items = [{"role": "user", "content": "go"}, {"type": "function_call", "call_id": "a"},
             {"type": "function_call", "call_id": "b"}, _out("a"), _out("b"), {"role": "assistant", "content": "ok"}]
    shown = AgentRuntime._with_call_events(runtime, items)
    assert shown[:5] == items[:5]
    assert shown[5] == {"role": "user", "content": HARNESS_FACT_PREFIX + "a need's gap grew"}
    assert shown[6] == items[5]
    assert AgentRuntime._with_call_events(runtime, items) == shown


def test_on_the_sdk_route_a_tool_result_carries_no_events():
    runtime = SimpleNamespace(take_mid_turn_events=lambda: "a fact", responses_kernel=None, events_after_call={})
    ctx = SimpleNamespace(context=SimpleNamespace(runtime=runtime), tool_call_id="c1")
    assert _with_events(ctx, {"success": True}) == {"success": True}
    assert runtime.events_after_call == {"c1": "a fact"}


def test_on_the_responses_route_events_are_an_input_after_the_outputs():
    steered = []
    kernel = SimpleNamespace(is_running=True, steer=steered.append)
    runtime = SimpleNamespace(take_mid_turn_events=lambda: "a fact", responses_kernel=kernel)
    ctx = SimpleNamespace(context=SimpleNamespace(runtime=runtime), tool_call_id="c1")
    assert _with_events(ctx, {"success": True}) == {"success": True}
    assert steered == [HARNESS_FACT_PREFIX + "a fact"]


def test_events_stay_while_their_call_is_in_the_history_however_many():
    runtime = SimpleNamespace(events_after_call={f"c{n}": f"fact {n}" for n in range(600)})
    items = [item for n in range(600) for item in ({"type": "function_call", "call_id": f"c{n}"}, _out(f"c{n}"))]
    shown = AgentRuntime._with_call_events(runtime, items)
    assert shown[2] == {"role": "user", "content": HARNESS_FACT_PREFIX + "fact 0"}
    assert len(shown) == 1800
    # Once a call has left the history (a compaction or the session window), its events go with it.
    later = AgentRuntime._with_call_events(runtime, items[2:])
    assert "c0" not in runtime.events_after_call
    assert later == shown[3:]
