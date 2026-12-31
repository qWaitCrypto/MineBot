"""Event-loop stall watchdog.

The Body loop, the Decision channel and the IPC readers share one asyncio
loop with the Agent's bookkeeping. When synchronous work holds the loop, every
real-time layer stops at once: the whole trace can go silent in stretches of
seconds, and a Decision request bounded by ``wait_for(2.0)`` can come back
many seconds late.
Nothing recorded who held the loop.

A heartbeat task marks the loop alive. A daemon thread notices when the mark
is late and samples the loop thread's stack while it is still blocked; the
next heartbeat reports the stall with those samples and the garbage-collection
time spent inside it. The watchdog only observes; it never interrupts the loop.

A collection holds the interpreter lock whichever thread runs it, so one started
by an IPC reader or a writer thread stops the loop as surely as its own. Every
collection is timed, with the thread and the oldest generation it reached.
Once in a while the heartbeat counts the tracked objects by type (heap_census),
so a run says what a full collection has to walk; that pause is reported as the
census's own and not as a stall.
"""

from __future__ import annotations

import asyncio
import gc
import sys
import threading
import time
import traceback
from collections import deque
from typing import Any

STALL_THRESHOLD_S = 0.5
HEARTBEAT_INTERVAL_S = 0.1
# Later samples show whether one call held the loop throughout or several did.
SAMPLE_AT_S = (STALL_THRESHOLD_S, 2.0, 5.0)
STACK_FRAMES = 24
# A census walks every tracked object: rare enough to cost little in a long run.
CENSUS_EVERY_S = 1800.0
CENSUS_TYPES = 15
# The longest containers, with a sample key, hint at which structure keeps growing.
CENSUS_LARGEST = 8


class LoopWatchdog:
    def __init__(self, trace: Any, *, threshold_s: float = STALL_THRESHOLD_S,
                 interval_s: float = HEARTBEAT_INTERVAL_S,
                 sample_at_s: tuple[float, ...] = SAMPLE_AT_S,
                 census_every_s: float | None = CENSUS_EVERY_S) -> None:
        self.trace = trace
        self.threshold_s = threshold_s
        self.interval_s = interval_s
        self.sample_at_s = tuple(sorted(sample_at_s))
        # Reentrant: a collection can start while the loop thread holds it.
        self._lock = threading.RLock()
        self._beat = time.monotonic()
        self._samples: list[dict[str, object]] = []
        self._gc_s = 0.0
        self._gc_started: float | None = None
        self._gc_generation = -1
        self._gc_threads: set[str] = set()
        self.census_every_s = census_every_s
        self._census_due = 0.0
        self.gc_total_s = 0.0
        self.full_collections = 0
        self._loop_thread: int | None = None
        self._task: asyncio.Task[None] | None = None
        self._thread: threading.Thread | None = None
        self._stopped = threading.Event()
        # The run's account, emitted at stop as event_loop_stalls.
        self.stalls = 0
        self.stalled_total_s = 0.0
        self.longest_stall_s = 0.0

    def start(self) -> None:
        if self._task is not None:
            return
        self._loop_thread = threading.get_ident()
        self._beat = time.monotonic()
        if self.census_every_s is not None:
            self._census_due = self._beat + self.census_every_s
        self._stopped.clear()
        gc.callbacks.append(self._on_gc)
        self._task = asyncio.get_running_loop().create_task(self._heartbeat())
        self._thread = threading.Thread(target=self._watch, name="loop-watchdog", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        if self._task is not None:
            self.trace.emit("event_loop_stalls", count=self.stalls, total_s=round(self.stalled_total_s, 3),
                            longest_s=round(self.longest_stall_s, 3), threshold_s=self.threshold_s,
                            gc_total_s=round(self.gc_total_s, 3), full_collections=self.full_collections)
        self._stopped.set()
        if self._on_gc in gc.callbacks:
            gc.callbacks.remove(self._on_gc)
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=1.0)

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(self.interval_s)
            now = time.monotonic()
            with self._lock:
                late = now - self._beat - self.interval_s
                samples, self._samples = self._samples, []
                gc_s, self._gc_s = self._gc_s, 0.0
                generation, self._gc_generation = self._gc_generation, -1
                threads, self._gc_threads = self._gc_threads, set()
                self._beat = now
            if late >= self.threshold_s:
                self.stalls += 1
                self.stalled_total_s += late
                self.longest_stall_s = max(self.longest_stall_s, late)
                self.trace.emit(
                    "event_loop_stalled", stalled_s=round(late, 3), gc_s=round(gc_s, 3),
                    gc_generation=generation if generation >= 0 else None, gc_threads=sorted(threads),
                    allocated_blocks=sys.getallocatedblocks(), samples=samples,
                )
            if self.census_every_s is not None and now >= self._census_due:
                self._census()
                self._census_due = time.monotonic() + self.census_every_s

    def _census(self) -> None:
        started = time.monotonic()
        counts: dict[str, int] = {}
        largest: list[tuple[int, str, str]] = []
        objects = gc.get_objects()
        for item in objects:
            kind = type(item)
            name = kind.__qualname__
            counts[name] = counts.get(name, 0) + 1
            if kind is dict or kind is list or kind is set or kind is deque:
                size = len(item)
                if size >= 1000 and (len(largest) < CENSUS_LARGEST or size > largest[-1][0]):
                    sample = next(iter(item), None)
                    largest.append((size, name, repr(sample)[:80]))
                    largest.sort(key=lambda row: row[0], reverse=True)
                    del largest[CENSUS_LARGEST:]
        tracked = len(objects)
        del objects
        top = sorted(counts.items(), key=lambda pair: pair[1], reverse=True)[:CENSUS_TYPES]
        census_s = time.monotonic() - started
        with self._lock:
            # The census's own pause is not a stall of the loop's work.
            self._beat = time.monotonic()
        self.trace.emit("heap_census", tracked=tracked, frozen=gc.get_freeze_count(),
                        allocated_blocks=sys.getallocatedblocks(), census_s=round(census_s, 3),
                        types=[[name, count] for name, count in top],
                        largest=[{"type": name, "len": size, "first": sample} for size, name, sample in largest])

    def _watch(self) -> None:
        sampled_beat = None
        taken = 0
        while not self._stopped.wait(self.interval_s / 2):
            with self._lock:
                beat = self._beat
            if beat != sampled_beat:
                sampled_beat, taken = beat, 0
            behind = time.monotonic() - beat - self.interval_s
            if taken < len(self.sample_at_s) and behind >= self.sample_at_s[taken]:
                sample = {"at_s": round(behind, 3), "stack": self._loop_stack(),
                          "others": self._other_threads()}
                with self._lock:
                    if self._beat == beat:
                        self._samples.append(sample)
                taken += 1

    def _loop_stack(self) -> list[str]:
        frame = sys._current_frames().get(self._loop_thread or -1)
        if frame is None:
            return []
        return [line.rstrip() for line in traceback.format_stack(frame)[-STACK_FRAMES:]]

    def _other_threads(self) -> list[dict[str, object]]:
        """What the other threads are doing while the loop is blocked.

        The loop's own stack shows where it waits, not who holds what it
        waits for: a lock, the database, or the interpreter itself. Threads
        parked in a wait or a queue are left out.
        """
        names = {thread.ident: thread.name for thread in threading.enumerate()}
        idle = ("threading.py", "queue.py", "selectors.py", "concurrent/futures/thread.py")
        busy: list[dict[str, object]] = []
        for ident, frame in sys._current_frames().items():
            if ident in {self._loop_thread, threading.get_ident()}:
                continue
            inner = traceback.extract_stack(frame)[-3:]
            if not inner or inner[-1].filename.endswith(idle):
                continue
            busy.append({
                "thread": names.get(ident, str(ident)),
                "stack": [f"{entry.filename.rsplit('/minebot/', 1)[-1]}:{entry.lineno} {entry.name}" for entry in inner],
            })
        return busy

    def _on_gc(self, phase: str, info: dict[str, Any]) -> None:
        # Under the interpreter lock one collection runs at a time, on whatever
        # thread allocated past the threshold, and every other thread waits.
        if phase == "start":
            self._gc_started = time.monotonic()
        elif self._gc_started is not None:
            elapsed = time.monotonic() - self._gc_started
            self._gc_started = None
            generation = int(info.get("generation", -1))
            with self._lock:
                self._gc_s += elapsed
                self.gc_total_s += elapsed
                self._gc_generation = max(self._gc_generation, generation)
                if generation == 2:
                    self.full_collections += 1
                if elapsed >= 0.01:
                    self._gc_threads.add(threading.current_thread().name)


__all__ = ["LoopWatchdog"]
