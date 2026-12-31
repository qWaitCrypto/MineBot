import asyncio
import gc
import threading
import time
import unittest

from minebot.app.loop_watchdog import LoopWatchdog


class Trace:
    def __init__(self):
        self.events = []

    def emit(self, event, **fields):
        self.events.append({"event": event, **fields})


class SampleHolder:
    pass


def hold_the_loop(seconds):
    time.sleep(seconds)


class LoopWatchdogTests(unittest.TestCase):
    def test_a_blocked_loop_is_reported_with_the_blocking_stack(self):
        trace = Trace()

        async def scenario():
            watchdog = LoopWatchdog(trace, threshold_s=0.2, interval_s=0.05, sample_at_s=(0.2, 0.5))
            watchdog.start()
            await asyncio.sleep(0.2)
            hold_the_loop(0.7)
            await asyncio.sleep(0.2)
            await watchdog.stop()

        asyncio.run(scenario())

        stalls = [event for event in trace.events if event["event"] == "event_loop_stalled"]
        self.assertEqual(len(stalls), 1)
        self.assertGreaterEqual(stalls[0]["stalled_s"], 0.6)
        self.assertEqual(len(stalls[0]["samples"]), 2)
        self.assertTrue(any("hold_the_loop" in line for line in stalls[0]["samples"][0]["stack"]))
        # The run's account at stop: how many, how long in all, the longest.
        account = trace.events[-1]
        self.assertEqual(account["event"], "event_loop_stalls")
        self.assertEqual(account["count"], 1)
        self.assertEqual(account["longest_s"], stalls[0]["stalled_s"])
        self.assertEqual(account["total_s"], stalls[0]["stalled_s"])

    def test_a_loop_waiting_on_another_thread_names_that_thread(self):
        trace = Trace()
        lock = threading.Lock()
        holding = threading.Event()
        watchdog = LoopWatchdog(trace, threshold_s=0.2, interval_s=0.05, sample_at_s=(0.2, 0.4))

        def hold_the_lock_busy():
            with lock:
                holding.set()
                # Keep the thread visible until a sample has been recorded.
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with watchdog._lock:
                        if watchdog._samples:
                            return
                    time.sleep(0.005)

        async def scenario():
            watchdog.start()
            await asyncio.sleep(0.2)
            worker = threading.Thread(target=hold_the_lock_busy, name="busy-writer")
            worker.start()
            holding.wait()
            with lock:  # the loop waits for the busy thread
                pass
            worker.join()
            await asyncio.sleep(0.2)
            await watchdog.stop()

        asyncio.run(scenario())

        stalls = [event for event in trace.events if event["event"] == "event_loop_stalled"]
        self.assertTrue(stalls)
        others = [other for stall in stalls for sample in stall["samples"] for other in sample["others"]]
        self.assertTrue(any(o["thread"] == "busy-writer" and any("hold_the_lock_busy" in f for f in o["stack"])
                            for o in others))

    def test_a_collection_on_another_thread_counts_as_the_loops_stall(self):
        trace = Trace()
        heap = [{"cell": [index], "pair": (index, [index])} for index in range(400_000)]
        worker = threading.Thread(target=gc.collect, name="ipc-reader-like")

        async def scenario():
            watchdog = LoopWatchdog(trace, threshold_s=0.01, interval_s=0.005, sample_at_s=(0.01,),
                                    census_every_s=None)
            watchdog.start()
            await asyncio.sleep(0.05)
            worker.start()
            worker.join()
            await asyncio.sleep(0.05)
            await watchdog.stop()

        asyncio.run(scenario())
        del heap

        stalls = [event for event in trace.events if event["event"] == "event_loop_stalled"
                  and "ipc-reader-like" in event["gc_threads"]]
        self.assertTrue(stalls)
        self.assertGreater(stalls[0]["gc_s"], 0.0)
        self.assertEqual(stalls[0]["gc_generation"], 2)
        account = trace.events[-1]
        self.assertGreaterEqual(account["full_collections"], 1)
        self.assertGreater(account["gc_total_s"], 0.0)

    def test_a_census_names_the_tracked_types_and_is_not_a_stall(self):
        trace = Trace()
        keep = [SampleHolder() for _ in range(20_000)]

        async def scenario():
            watchdog = LoopWatchdog(trace, threshold_s=0.2, interval_s=0.02, census_every_s=0.05)
            watchdog.start()
            await asyncio.sleep(0.2)
            await watchdog.stop()

        asyncio.run(scenario())
        del keep

        censuses = [event for event in trace.events if event["event"] == "heap_census"]
        self.assertTrue(censuses)
        self.assertIn("SampleHolder", dict(censuses[0]["types"]))
        self.assertTrue(any(row["type"] == "list" and row["len"] >= 20_000 for row in censuses[0]["largest"]))
        self.assertGreater(censuses[0]["tracked"], 20_000)
        self.assertFalse([event for event in trace.events if event["event"] == "event_loop_stalled"])

    def test_a_running_loop_reports_nothing(self):
        trace = Trace()

        async def scenario():
            watchdog = LoopWatchdog(trace, threshold_s=0.2, interval_s=0.05, census_every_s=None)
            watchdog.start()
            for _ in range(10):
                await asyncio.sleep(0.05)
            await watchdog.stop()

        asyncio.run(scenario())

        self.assertEqual([event["event"] for event in trace.events], ["event_loop_stalls"])
        self.assertEqual(trace.events[0]["count"], 0)


if __name__ == "__main__":
    unittest.main()
