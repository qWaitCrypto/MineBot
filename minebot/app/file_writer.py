"""One thread that does a file owner's writes in order, off the event loop.

Called on an event loop, a write is queued: a file write there waits on the
disk, and under load the whole loop (the Body, the Decision channel, the IPC
readers) waited with it. Called anywhere else (a program thread, a tool, a
test), a write runs at once after the queued ones, so its caller finds it done.
"""

from __future__ import annotations

import asyncio
import atexit
import queue
import threading
from typing import Callable


class FileWriter:
    def __init__(self, name: str) -> None:
        self._queue: queue.SimpleQueue[tuple[Callable[..., object], tuple]] = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._loop, name=name, daemon=True)
        self._thread.start()
        # Writes that raised on the thread: there is no caller left to tell.
        self.failures = 0
        atexit.register(self.flush)

    def write(self, fn: Callable[..., object], *args: object) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self.flush()
            fn(*args)
            return
        self._queue.put((fn, args))

    def flush(self, timeout_s: float = 2.0) -> None:
        if threading.current_thread() is self._thread or not self._thread.is_alive():
            return
        done = threading.Event()
        self._queue.put((done.set, ()))
        done.wait(timeout=timeout_s)

    def _loop(self) -> None:
        while True:
            fn, args = self._queue.get()
            try:
                fn(*args)
            except Exception:
                self.failures += 1


__all__ = ["FileWriter"]
