import gc
import os
import unittest
from unittest import mock

from minebot.app.real_server_session import freeze_startup_heap


class Trace:
    def __init__(self):
        self.events = []

    def emit(self, event, **fields):
        self.events.append({"event": event, **fields})


class FreezeStartupHeapTests(unittest.TestCase):
    def tearDown(self):
        gc.unfreeze()

    def test_start_up_objects_leave_the_collected_generations(self):
        trace = Trace()
        kept = [{"cell": [index]} for index in range(10_000)]
        with mock.patch.dict(os.environ, {"MINEBOT_GC_FREEZE": "1"}):
            freeze_startup_heap(trace)
        self.assertGreaterEqual(gc.get_freeze_count(), len(kept))
        self.assertFalse(any(gc.is_tracked(kept) and kept is item for item in gc.get_objects()))
        self.assertEqual(trace.events[-1]["event"], "gc_frozen")
        self.assertTrue(trace.events[-1]["enabled"])

    def test_the_comparison_switch_leaves_the_collector_alone(self):
        trace = Trace()
        before = gc.get_freeze_count()
        with mock.patch.dict(os.environ, {"MINEBOT_GC_FREEZE": "0"}):
            freeze_startup_heap(trace)
        self.assertEqual(gc.get_freeze_count(), before)
        self.assertEqual(trace.events[-1], {"event": "gc_frozen", "frozen": 0, "seconds": 0.0, "enabled": False})


if __name__ == "__main__":
    unittest.main()
