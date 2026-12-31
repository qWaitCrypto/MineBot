"""A persisted raw Decision frame must reproduce the sent ordered request."""
import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import patch

from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app.observability import JsonlObservationSink
from minebot.app.runtime_trace import RuntimeTrace
from minebot.app.trace_facts import read_trace


class CapturingDecision:
    def __init__(self):
        self.sent = []

    async def ask(self, request, **kwargs):
        self.sent.append(copy.deepcopy(request))
        return SimpleNamespace(raw=None)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def test_recorded_raw_running_frame_recompiles_the_sent_request_in_the_same_order(tmp_path):
    path = tmp_path / "trace.jsonl"
    client = CapturingDecision()
    trace = RuntimeTrace(sink=JsonlObservationSink(path))
    runtime = SimpleNamespace(trace=trace, decision_client=client,
                              agent_context=SimpleNamespace(goal_text="Collect the requested materials"))
    compiler = CallSupervisor(runtime)
    raw = {"tool": "collect_resource", "state": "running", "phase": "collecting",
           "elapsed_s": 2.5, "since_progress_s": 0.5, "last_progress_signal": "inventory",
           "facts": {"inventory": {"oak_log": 3, "coal": 1}, "health": 20, "food": 20,
                     "oxygen": 300, "pos": [4, 64, 8]}}
    params = {"item": "oak_log", "count": 4, "intent": "Have four oak logs"}
    context = {"intent": "Have four oak logs", "node_description": "Have four oak logs"}
    tool = SimpleNamespace(name="collect_resource")
    with patch("time.monotonic", return_value=100):
        execution = compiler._frame(raw)
        asyncio.run(compiler.judge("call-1", tool, params, execution, 0,
                                  supervision_context=context))
    trace.close()
    record = next(row for row in read_trace(path.read_text().splitlines())
                  if row["event"] == "call_supervision_request")
    recompiler = CallSupervisor(runtime)
    saved, inputs = record["frame_input"], record["compiler_input"]
    recompiler._vitals._samples = copy.deepcopy(saved["vital_samples"])
    with patch("time.monotonic", return_value=saved["monotonic_s"]):
        restored = recompiler._frame(saved["execution"])
        options = recompiler._options_for(tool, {"tool": tool.name, "params": inputs["params"],
            "supervision_context": inputs["supervision_context"]}, execution=restored)
        request = recompiler._question("call-1", tool, inputs["params"], restored,
            idle_s=record["idle_s"], purpose=record["purpose"], options=options,
            supervision_context=inputs["supervision_context"])
    # Private values judge removes before the request is sent; the work question is recorded beside the request.
    for private in ("_request_chars", "_request_chars_before", "_frame"):
        request.pop(private, None)
    assert encoded(request.pop("_work", None)) == encoded(record["work_request"])
    # The running frame's own "is the intent shown?" request is recorded
    # beside the main one and recompiles the same way.
    assert encoded(request.pop("_done")) == encoded(record["done_request"])
    assert encoded(request) == encoded(client.sent[0])
    assert encoded(record["request"]) == encoded(client.sent[0])
