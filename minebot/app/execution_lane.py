"""Serialized Body execution lane and its typed failures.

Lane scheduling is independent of the capabilities of individual tools.

One physical writer means one lane: every mutating tool call runs on this
single worker thread, and cancellation is cooperative so a Body request can
settle before the lane reports idle.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError as FutureCancelledError
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from minebot.contract import (
    ExecutionCancellation,
    ExecutionCancelled,
    execution_cancellation_scope,
)

EXECUTION_LANE_POLL_S = 0.01
EXECUTION_LANE_CANCEL_TIMEOUT_S = 30.0


class SerialExecutionLane:
    """Run synchronous Body work off-loop and serialize it per runtime."""

    def __init__(self, *, thread_name: str = "minebot-body") -> None:
        self._thread_name = thread_name
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=thread_name)
        self._control_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix=f"{thread_name}-control",
        )
        self._futures: dict[Future[Any], ExecutionCancellation] = {}
        self._lock = threading.Lock()
        self._closed = False

    async def run(
        self,
        callback: Callable[..., Any],
        *args: object,
        timeout_s: float | None = None,
    ) -> Any:
        if timeout_s is not None and timeout_s <= 0:
            raise ValueError("execution timeout_s must be > 0")
        submitted_at = time.monotonic()
        started = threading.Event()
        started_at: list[float] = []
        cancellation = ExecutionCancellation()

        def invoke() -> Any:
            started_at.append(time.monotonic())
            if timeout_s is not None:
                cancellation.deadline = started_at[0] + timeout_s
            started.set()
            with execution_cancellation_scope(cancellation):
                return callback(*args)

        with self._lock:
            if self._closed:
                raise RuntimeError("execution lane is closed")
            future = self._executor.submit(invoke)
            self._futures[future] = cancellation
        future.add_done_callback(self._discard)
        try:
            while not future.done():
                if timeout_s is not None and started.is_set():
                    elapsed_s = time.monotonic() - started_at[0]
                    if elapsed_s >= timeout_s:
                        cancellation.cancel("execution_timeout")
                        future.cancel()
                        raise ToolExecutionTimeout(
                            timeout_s=timeout_s,
                            execution_elapsed_s=elapsed_s,
                            queue_wait_s=started_at[0] - submitted_at,
                        )
                await asyncio.sleep(EXECUTION_LANE_POLL_S)
            if future.cancelled():
                raise asyncio.CancelledError
            try:
                return future.result()
            except ExecutionCancelled as exc:
                if exc.reason == "execution_timeout" and timeout_s is not None:
                    raise ToolExecutionTimeout(
                        timeout_s=timeout_s,
                        execution_elapsed_s=time.monotonic() - started_at[0],
                        queue_wait_s=started_at[0] - submitted_at,
                    ) from exc
                raise asyncio.CancelledError from exc
            except FutureCancelledError as exc:
                raise asyncio.CancelledError from exc
        except asyncio.CancelledError:
            cancellation.cancel("asyncio_cancelled")
            future.cancel()
            raise

    def request_cancel(self, reason: str) -> int:
        """Cancel every running or queued callback and retire its thread.

        The cancelled callback unwinds on its own thread to its next
        checkpoint; the next admitted callback starts on a fresh thread at
        once instead of queueing behind that unwinding. Serialization of Body
        writes holds through the claim generation: a retired callback's next
        Body write is refused (registry.execute_tool, RealClientBody.execute).
        """

        with self._lock:
            pending = list(self._futures.items())
            running = [future for future, _cancellation in pending if not future.done()]
            if running and not self._closed:
                retired = self._executor
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=self._thread_name)
                retired.shutdown(wait=False)
        for future, cancellation in pending:
            cancellation.cancel(reason)
            future.cancel()
        return len(running)

    async def run_control(self, callback: Callable[..., Any], *args: object) -> Any:
        """Run an out-of-band Body control call that may preempt the writer."""

        with self._lock:
            if self._closed:
                raise RuntimeError("execution lane is closed")
            executor = self._control_executor
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(executor, callback, *args)

    async def wait_idle(self, *, timeout_s: float = EXECUTION_LANE_CANCEL_TIMEOUT_S) -> bool:
        deadline = time.monotonic() + max(0.0, timeout_s)
        while self.active_count:
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(EXECUTION_LANE_POLL_S)
        return True

    @property
    def active_count(self) -> int:
        with self._lock:
            return sum(not future.done() for future in self._futures)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self.request_cancel("execution_lane_closed")
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._control_executor.shutdown(wait=True, cancel_futures=True)

    def _discard(self, future: Future[Any]) -> None:
        with self._lock:
            self._futures.pop(future, None)


class ToolExecutionTimeout(TimeoutError):
    """A tool exceeded its budget after entering the serialized execution lane."""

    def __init__(
        self,
        *,
        timeout_s: float,
        execution_elapsed_s: float,
        queue_wait_s: float,
    ) -> None:
        super().__init__(f"tool execution exceeded {timeout_s:.3f}s")
        self.diagnostics = {
            "timeout_s": timeout_s,
            "execution_elapsed_s": execution_elapsed_s,
            "queue_wait_s": queue_wait_s,
        }


class BodyRecoveryRequired(RuntimeError):
    """Raised when a Body-critical fact must preempt the model turn."""

    def __init__(self, reason: str, *, facts: dict[str, object] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.facts = dict(facts or {})


__all__ = [
    "SerialExecutionLane",
    "ToolExecutionTimeout",
    "BodyRecoveryRequired",
]
