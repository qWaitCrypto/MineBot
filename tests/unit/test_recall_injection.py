import asyncio
import unittest

from minebot.app.recall import FanOutRecall
from minebot.app.runner import AgentRuntime
from minebot.brain.context import HARNESS_FACT_PREFIX, AgentContext
from minebot.brain.recall import RecallItem, RecallKind, RecallResult


class _Trace:
    def emit(self, *args, **kwargs):
        pass


class _Recall:
    def __init__(self, result):
        self.result = result

    def recall(self, query):
        return self.result


def _runtime(recall):
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.recall = recall
    # A Body without a sample cache (no latest_state): the last state seen is the one set here.
    runtime.body = object()
    runtime.last_known_body_state = {"pos": [4.0, 70.0, 9.0], "dimension": "overworld"}
    runtime.agent_context = AgentContext(system_prompt="stable", goal_text="collect iron")
    runtime.trace = _Trace()

    async def run_read(callback, query, timeout_s=None):
        return callback(query)

    runtime.run_read = run_read
    return runtime


class RecallInjectionTests(unittest.TestCase):
    def test_recall_is_one_harness_fact_and_previous_items_are_not_repeated(self):
        item = RecallItem(
            RecallKind.MEMORY,
            "memory:danger",
            {"excerpt": "lava damage here", "point": [4, 70, 9]},
            "observed",
        )
        runtime = _runtime(_Recall(RecallResult(items=(item,))))
        stable_before = runtime.agent_context.compile().text

        asyncio.run(runtime._attach_turn_recall())
        first, count = runtime.agent_context.pending_turn_input(fallback="fallback")
        self.assertEqual(count, 1)
        self.assertTrue(first.startswith(HARNESS_FACT_PREFIX + "Recalled: lava damage here"))
        runtime.agent_context.acknowledge_turn_input(count)

        asyncio.run(runtime._attach_turn_recall())
        second, second_count = runtime.agent_context.pending_turn_input(fallback="fallback")
        self.assertEqual((second, second_count), ("fallback", 0))
        asyncio.run(runtime._attach_turn_recall())
        self.assertEqual(runtime.agent_context.pending_turn_input(fallback="fallback"), ("fallback", 0))
        self.assertEqual(stable_before, runtime.agent_context.compile().text)

    def test_recall_error_does_not_create_turn_input(self):
        class Broken:
            def recall(self, query):
                raise TimeoutError("recall budget elapsed")

        runtime = _runtime(Broken())
        asyncio.run(runtime._attach_turn_recall())
        self.assertEqual(runtime.agent_context.pending_turn_input(fallback="continue"), ("continue", 0))

    def test_recall_timeout_does_not_create_turn_input(self):
        runtime = _runtime(_Recall(RecallResult()))

        async def stalled_read(callback, query, timeout_s=None):
            await asyncio.sleep(1)

        runtime.run_read = stalled_read
        asyncio.run(runtime._attach_turn_recall())
        self.assertEqual(runtime.agent_context.pending_turn_input(fallback="continue"), ("continue", 0))

    def test_turn_recall_reads_only_the_indexed_stores(self):
        # Once a run had grown, every turn's recall timed out (0.15 s): the
        # conversation archive scan and the tool-observation LIKE scan took
        # longer than that, both growing with the run; the
        # memory store (danger spots) answered in 2 ms but never got a turn.
        scanned = []

        class Unindexed:
            def __init__(self, kind):
                self.kind = kind

            def search(self, text, *, limit):
                scanned.append(self.kind)
                return ()

        class Memory:
            kind = RecallKind.MEMORY

            def search_query(self, query):
                return (RecallItem(RecallKind.MEMORY, "memory:death", {"excerpt": "died to lava here"}, "observed"),)

        recall = FanOutRecall([
            Memory(),
            Unindexed(RecallKind.CONVERSATION),
            Unindexed(RecallKind.OBSERVATION),
            Unindexed(RecallKind.SKILL),
        ])
        runtime = _runtime(recall)
        # Words of the moment (a failed call) are what the skill catalog is asked with.
        runtime._note_failed_body_call("dig_down", {"success": False, "reason": "no_path"})
        asyncio.run(runtime._attach_turn_recall())
        text, count = runtime.agent_context.pending_turn_input(fallback="continue")
        self.assertEqual(count, 1)
        self.assertIn("died to lava here", text)
        self.assertEqual(scanned, [RecallKind.SKILL])

    def test_two_turn_stable_prefix_is_byte_identical(self):
        items = tuple(
            RecallItem(RecallKind.MEMORY, f"memory:{i}", {"excerpt": f"fact {i}"}, "observed")
            for i in range(8)
        )
        runtime = _runtime(_Recall(RecallResult(items=items)))
        first_prefix = runtime.agent_context.compile().text
        asyncio.run(runtime._attach_turn_recall())
        input_one, count = runtime.agent_context.pending_turn_input(fallback="continue")
        runtime.agent_context.acknowledge_turn_input(count)
        second_prefix = runtime.agent_context.compile().text
        asyncio.run(runtime._attach_turn_recall())
        input_two, _ = runtime.agent_context.pending_turn_input(fallback="continue")
        self.assertEqual(first_prefix, second_prefix)
        # At most six a turn; the next turn shows the ones not shown.
        self.assertIn("fact 5", input_one)
        self.assertNotIn("fact 6", input_one)
        self.assertIn("fact 6", input_two)
        self.assertNotIn("fact 0", input_two)


if __name__ == "__main__":
    unittest.main()
