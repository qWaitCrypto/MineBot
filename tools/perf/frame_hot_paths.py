"""Time the work one Decision frame does on the session's event loop.

usage: python tools/perf/frame_hot_paths.py [--runs N] [--code PATH] [--dump FILE]

The fixture (tests/fixtures/ladder_frame.json) is one idle frame of a long
survival run: the Body facts the frame was built from, the ladder items with
their run state and last end, the Body's world record, and the
request the frame sent. Each case runs the real code on it:

  frame    BodyLoop._frame: the facts of one frame, ladder loop included
  question the idle options and question compiled from the frame's facts
  trace    RuntimeTrace.emit of the frame's call_supervision_request
  judge    BodyLoop.judge of a running frame (the Decision answer is instant)

It prints each case's median and range in ms over the runs and the garbage
collections they set off; then, on a trace set up as a live session's, the
objects it keeps after --heap running frames and how long one full garbage
collection takes with them. --code runs another checkout's code with
this fixture. --dump writes what the cases return, with the clock frozen,
so the output of two checkouts can be compared.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import gc
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "ladder_frame.json"


class _Store:
    """The life store's reads for the frame, copied out as LifeStore does."""

    def __init__(self, fixture: dict, world) -> None:
        self._profile = fixture["facts"]["life_profile"]
        self._items = {item["id"]: item for item in fixture["items"]}
        self.world = world

    def version(self):
        return (1, 1)

    def profile(self):
        return copy.deepcopy(self._profile)

    def project_state(self, project):
        return copy.deepcopy(self._items[str(project.get("id"))]["state"])

    def runs_since_written(self, project_id):
        return copy.deepcopy(self._items[project_id]["since"])

    def project_results(self, project_id=None, *, limit=3):
        return copy.deepcopy(self._items[project_id]["results"][-limit:])


class _Sink:
    """The trace file's side of the trace: the last records written."""

    def __init__(self) -> None:
        self.records: list[dict] = []

    def write(self, record) -> None:
        self.records = [*self.records[-9:], record]

    def close(self) -> None:
        return None


class _Decision:
    async def ask(self, request, *, priority=None):
        from minebot.app.decision_client import DecisionAnswer
        return DecisionAnswer("stay", {"answers": {"q": {"choice": "stay"}}}, 0.001, 1)

    async def close(self):
        return None


def _loop(fixture: dict, directory: Path, trace=None):
    from minebot.app.body_loop import BodyLoop
    from minebot.app.runtime_trace import RuntimeTrace
    from minebot.app.world_record import WorldRecord

    world_path = directory / "frame.world.jsonl"
    world_path.write_text("".join(json.dumps(row) + "\n" for row in fixture["world_rows"]), encoding="utf-8")
    runtime = SimpleNamespace(
        trace=trace or RuntimeTrace(session_id="bench", retain_limit=50, sink=_Sink()),
        decision_client=_Decision(),
        last_known_body_state={},
        execution_snapshots=SimpleNamespace(current=lambda: None, last=lambda: None),
    )
    loop = BodyLoop(runtime)
    loop.attach_life_store(_Store(fixture, WorldRecord(world_path)))
    return loop


def _raw_facts(fixture: dict) -> dict:
    missing = set(fixture["raw_facts_missing_keys"])
    return {key: value for key, value in fixture["facts"].items() if key not in missing}


def _question(loop, facts: dict):
    options = loop._without_failed_repeat(facts, loop._idle_options(facts))
    return options, loop._idle_frame(facts, options).request


def _trace(loop, facts: dict, options, request) -> dict:
    loop.runtime.trace.emit(
        "call_supervision_request", tool_call_id="idle-loop", tool="__idle__", purpose="idle_frame",
        loop_state="idle", fact_revision=1, request=request, request_chars=len(str(request)),
        frame_input=getattr(loop, "_last_frame_input", {"execution": {"facts": dict(facts)}}),
        compiler_input={"facts": dict(facts), "options": dict(options)},
        clock={"request_monotonic_s": time.monotonic()},
    )
    return loop.runtime.trace.events[-1]


def _judge(loop, frame: dict) -> dict:
    tool = SimpleNamespace(name="mine_block")
    asyncio.run(loop.judge("bench-call", tool, {"block": "minecraft:stone"}, frame, 1.0,
                           purpose="running_frame"))
    return next(event for event in reversed(loop.runtime.trace.sink.records)
                if event.get("event") == "call_supervision_request")


class _GcClock:
    def __init__(self) -> None:
        self.seconds = 0.0
        self.collections = [0, 0, 0]
        self._started = None

    def __call__(self, phase, info) -> None:
        if phase == "start":
            self._started = time.perf_counter()
        elif self._started is not None:
            self.seconds += time.perf_counter() - self._started
            self.collections[info["generation"]] += 1
            self._started = None


def _time(cases: dict, runs: int) -> dict:
    timings = {name: [] for name in cases}
    for _ in range(runs):
        for name, case in cases.items():  # interleaved, so drift favours no case
            started = time.perf_counter()
            case()
            timings[name].append((time.perf_counter() - started) * 1000.0)
    return timings


def _heap(fixture: dict, directory: Path, frames: int) -> tuple[int, float]:
    """Judge this many running frames on a trace set up as a live session's,
    then count the objects the trace keeps and time one full collection."""
    from minebot.app.real_server_session import TRACE_RETAIN_LIMIT
    from minebot.app.runner import RUN_OBSERVATION_EVENTS
    from minebot.app.runtime_trace import RuntimeTrace

    trace = RuntimeTrace(session_id="bench", sink=_Sink(), retain_limit=TRACE_RETAIN_LIMIT,
                         durable_events=RUN_OBSERVATION_EVENTS)
    loop = _loop(fixture, directory, trace)
    frame = loop._frame({"facts": _raw_facts(fixture)})
    gc.collect()
    before = len(gc.get_objects())
    for _ in range(frames):
        _judge(loop, frame)
    gc.collect()
    kept = len(gc.get_objects()) - before
    started = time.perf_counter()
    gc.collect()
    return kept, (time.perf_counter() - started) * 1000.0


def _freeze_clock() -> None:
    ticks = {"wall": 1_800_000_000.0, "mono": 1000.0}

    def wall():
        ticks["wall"] += 0.001
        return ticks["wall"]

    def mono():
        ticks["mono"] += 0.001
        return ticks["mono"]

    time.time = wall
    time.monotonic = mono

    from datetime import datetime, timezone

    from minebot.app import body_loop

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(ticks["wall"], tz or timezone.utc)

    body_loop.datetime = _Frozen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--code", type=Path, default=ROOT, help="checkout whose minebot package is timed")
    parser.add_argument("--dump", type=Path, help="write what the cases return, clock frozen")
    parser.add_argument("--heap", type=int, default=400, metavar="FRAMES",
                        help="running frames judged before counting what the trace keeps (0: skip)")
    args = parser.parse_args()
    sys.path.insert(0, str(args.code.resolve()))
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    import minebot
    print(f"code: {Path(minebot.__file__).resolve().parent}")

    with tempfile.TemporaryDirectory() as directory:
        if args.dump:
            _freeze_clock()
        loop = _loop(fixture, Path(directory))
        raw = _raw_facts(fixture)
        frame = loop._frame({"facts": copy.deepcopy(raw)})
        facts = frame["facts"]
        if args.dump:
            options, request = _question(loop, facts)
            out = {"frame_facts": facts, "frame_input": loop._last_frame_input,
                   "options": options, "request": request, "trace": _trace(loop, facts, options, request),
                   "judge": _judge(loop, frame)}
            args.dump.write_text(json.dumps(out, sort_keys=True, indent=1, default=repr), encoding="utf-8")
            print(f"wrote {args.dump}")
            return 0
        options, request = _question(loop, facts)
        cases = {
            "frame": lambda: loop._frame({"facts": raw}),
            "question": lambda: _question(loop, facts),
            "trace": lambda: _trace(loop, facts, options, request),
            "judge": lambda: _judge(loop, frame),
        }
        _time(cases, 2)  # warm caches and lazy imports
        clock = _GcClock()
        gc.callbacks.append(clock)
        timings = _time(cases, args.runs)
        gc.callbacks.remove(clock)
        print(f"{args.runs} runs per case, interleaved; ms per call")
        for name, values in timings.items():
            print(f"  {name:9s} median {statistics.median(values):8.2f}  range {min(values):8.2f} .. {max(values):8.2f}")
        frames = args.runs
        print(f"garbage collection during the runs: {clock.seconds * 1000.0 / frames:.2f} ms per run of all cases, "
              f"collections gen0/1/2 {clock.collections}")
        if args.heap:
            kept, full_ms = _heap(fixture, Path(directory), args.heap)
            print(f"after {args.heap} running frames the trace keeps {kept} objects; "
                  f"a full collection then takes {full_ms:.1f} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
