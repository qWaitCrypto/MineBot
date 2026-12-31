import asyncio
import time
import unittest
from datetime import datetime, timedelta, timezone

from minebot.app import turn_recall
from minebot.app.memory import MemoryWorkspace
from minebot.app.recall import FanOutRecall, MemoryRecallSource
from minebot.app.runner import AgentRuntime
from minebot.app.runtime_state import MemoryKind, MemorySource, RuntimeScope, RuntimeStateStore
from minebot.brain.context import AgentContext
from minebot.brain.recall import RecallItem, RecallKind
from minebot.contract import ToolResult


class _Trace:
    def __init__(self):
        self.events = []

    def emit(self, name, **payload):
        self.events.append((name, payload))


class _Event:
    def __init__(self, name, data):
        self.name = name
        self.data = data


NOW = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)


def _memory(handle, text, *, point=None, dimension="overworld", subject_key=None, occurrences=1, minutes_ago=0):
    return RecallItem(RecallKind.MEMORY, handle, {
        "excerpt": text, "point": point, "dimension": dimension, "subject_key": subject_key,
        "occurrences": occurrences, "updated_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
    }, "observed")


class SituationRecallRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.store = RuntimeStateStore(":memory:")
        self.workspace = MemoryWorkspace(self.store, RuntimeScope("server", "world", "Bot1"))
        runtime = AgentRuntime.__new__(AgentRuntime)
        runtime.recall = FanOutRecall([MemoryRecallSource(self.workspace)])
        runtime.memory_workspace = self.workspace
        # A Body without a sample cache (no latest_state): the last state seen is the one set here.
        runtime.body = object()
        runtime.last_known_body_state = {"pos": [0.0, 64.0, 0.0], "dimension": "overworld"}
        runtime.agent_context = AgentContext(system_prompt="stable", goal_text="collect iron")
        runtime.trace = _Trace()
        runtime._danger_memories_written = []
        self.runtime = runtime

    def tearDown(self):
        self.store.close()

    def _note(self, title, content, **geometry):
        return self.workspace.write(kind=MemoryKind.REFLECTIVE, source=MemorySource.SELF_INFERRED,
                                    title=title, content=content, **geometry)

    def _recalled(self):
        asyncio.run(self.runtime._attach_turn_recall())
        text, count = self.runtime.agent_context.pending_turn_input(fallback="")
        self.runtime.agent_context.acknowledge_turn_input(count)
        return text

    def test_a_failed_tool_brings_back_the_note_about_that_tool(self):
        self._note("dig_down lesson", "dig_down fails over bedrock; walk to stone first")
        self._note("iron", "collect iron from the ravine to the west")
        self.assertNotIn("dig_down fails", self._recalled())
        self.runtime._note_failed_body_call("dig_down", ToolResult(False, "blocked_by_bedrock", True))
        text = self._recalled()
        self.assertIn("Recalled: dig_down fails over bedrock; walk to stone first; noted just now", text)
        # The opening goal is not the query: the iron note stays out.
        self.assertNotIn("ravine", text)
        injected = [payload for name, payload in self.runtime.trace.events if name == "recall_injected"][-1]
        self.assertIn("dig_down", injected["terms"])
        self.assertEqual(injected["sources"]["memory"]["status"], "ok")

    def test_the_running_ladder_item_words_find_notes(self):
        self._note("roof", "a cobblestone shelter needs a roof or spiders climb in")

        class Manager:
            def item_running(self):
                return "night-shelter"

        class Loop:
            def current_life_profile(self):
                return {"projects": [{"id": "night-shelter", "intent": "Build a cobblestone shelter before night"}]}

        self.runtime.reflex_manager = Manager()
        self.runtime.body_loop = Loop()
        self.assertIn("cobblestone shelter needs a roof", self._recalled())

    def test_a_fall_brings_back_falls_remembered_elsewhere(self):
        frame = {"dimension": "overworld", "health": 12, "health_before": 20, "hurt_source": {"damage_type": "minecraft:fall"}}
        self.runtime.record_body_facts_memory({**frame, "position": [100.0, 64.0, -100.0]})
        self.runtime.record_body_facts_memory({**frame, "position": [-120.0, 70.0, 40.0]})
        self.runtime._recent_hurt = None  # those falls were long ago
        self.assertEqual(self._recalled(), "")  # both far away, nothing happened here
        self.runtime.record_body_facts_memory({**frame, "position": [0.0, 64.0, 0.0]})
        text = self._recalled()
        self.assertIn("fall damage here at (100.0, 64.0, -100.0): 141 blocks north-east of you; once", text)
        self.assertIn("fall damage here at (-120.0, 70.0, 40.0): 126 blocks west of you, 6 above; once", text)

    def test_a_slow_source_loses_only_its_own_items_and_the_trace_says_so(self):
        self.workspace.write(kind=MemoryKind.SPATIAL, source=MemorySource.OBSERVED, title="Lava",
                             content="lava damage here", evidence_ref="body:lava", subject_key="danger:lava:x",
                             dimension="overworld", point=(3.0, 64.0, 0.0))

        class SlowSkills:
            kind = RecallKind.SKILL

            def search(self, text, *, limit):
                time.sleep(0.8)
                return (RecallItem(RecallKind.SKILL, "skill:slow", {"name": "slow", "description": "dig_down"}, "skill"),)

        self.runtime.recall = FanOutRecall([MemoryRecallSource(self.workspace), SlowSkills()])
        self.runtime._note_failed_body_call("dig_down", {"success": False, "reason": "no_path"})
        text = self._recalled()
        self.assertIn("lava damage here at (3.0, 64.0, 0.0): 3 blocks east of you; once", text)
        self.assertNotIn("skill slow", text)
        sources = [payload for name, payload in self.runtime.trace.events if name == "recall_injected"][-1]["sources"]
        self.assertEqual(sources["skill"]["status"], "timeout")
        self.assertEqual(sources["memory"]["status"], "ok")
        self.assertLess(sources["memory"]["ms"], 200)

    def test_a_memory_is_shown_again_once_it_happened_again(self):
        death = _Event("death", {"position": [2.0, 64.0, 0.0], "dimension": "overworld", "hurt_source": {"name": "Zombie"}})
        self.runtime.record_body_event_memory(death)
        self.assertIn("died here; killed by Zombie", self._recalled())
        self.assertNotIn("died here", self._recalled())
        for key in self.runtime._danger_counted_at:
            self.runtime._danger_counted_at[key] -= 3600.0
        self.runtime.record_body_event_memory(death)
        self.assertIn("died here; killed by Zombie at (2.0, 64.0, 0.0): 2 blocks east of you; 2 times, last just now",
                      self._recalled())


class SituationTermsTests(unittest.TestCase):
    def test_terms_come_from_failures_hurt_and_the_ladder_item(self):
        terms = turn_recall.situation_terms(
            ladder_item="nether-portal", ladder_intent="Light the portal with flint and steel",
            failures=[("dig_down", "blocked_by_bedrock")], hurt=("death", "Zombie"),
        )
        self.assertEqual(
            [(term.text, term.weight) for term in terms],
            [("died", 0.5), ("Zombie", 1.0), ("dig_down", 1.0), ("blocked_by_bedrock", 0.5),
             ("nether-portal", 0.5), ("light", 0.25), ("portal", 0.25), ("flint", 0.25), ("steel", 0.25)],
        )


class RankingAndWordingTests(unittest.TestCase):
    situation = turn_recall.Situation(position=(0.0, 64.0, 0.0), dimension="overworld")

    def test_direction_distance_and_height_from_the_body(self):
        self.assertEqual(turn_recall.where_from_body((16.0, 52.0, -16.0), (0.0, 64.0, 0.0)), "23 blocks north-east of you, 12 below")
        self.assertEqual(turn_recall.where_from_body((0.5, 64.0, 0.5), (0.0, 64.0, 0.0)), "where you are now")
        self.assertEqual(turn_recall.where_from_body((0.0, 70.0, 0.0), (0.0, 64.0, 0.0)), "6 blocks above you")
        self.assertEqual(turn_recall.where_from_body((-10.0, 64.0, 10.0), (0.0, 64.0, 0.0)), "14 blocks south-west of you")

    def test_a_danger_says_what_where_how_far_how_long_ago_and_how_often(self):
        item = _memory("memory:d", "died here; killed by Zombie", point=[16.0, 52.0, -16.0],
                       subject_key="danger:death:overworld:4:13:-4", occurrences=3, minutes_ago=12)
        self.assertEqual(
            turn_recall.render(item, self.situation, NOW),
            "died here; killed by Zombie at (16.0, 52.0, -16.0): 23 blocks north-east of you, 12 below; 3 times, last 12 min ago",
        )
        nether = _memory("memory:n", "lava damage here", point=[1.0, 2.0, 3.0], dimension="the_nether",
                         subject_key="danger:lava:the_nether:0:0:1", minutes_ago=180)
        self.assertEqual(turn_recall.render(nether, self.situation, NOW), "lava damage here at (1.0, 2.0, 3.0) in the_nether; once, 3 h ago")

    def test_nearer_newer_more_often_and_matching_rank_first(self):
        far = _memory("memory:far", "died here", point=[30.0, 64.0, 0.0], subject_key="danger:a", minutes_ago=600)
        near = _memory("memory:near", "died here", point=[4.0, 64.0, 0.0], subject_key="danger:b", minutes_ago=600)
        often = _memory("memory:often", "died here", point=[30.0, 64.0, 0.0], subject_key="danger:c", occurrences=5, minutes_ago=600)
        newer = _memory("memory:newer", "died here", point=[30.0, 64.0, 0.0], subject_key="danger:d", minutes_ago=1)
        note = _memory("memory:note", "dig_down fails over bedrock", minutes_ago=600)
        ranked = [entry.item.handle for entry in turn_recall.choose([far, near, often, newer, note], self.situation, NOW)]
        self.assertLess(ranked.index("memory:near"), ranked.index("memory:far"))
        self.assertLess(ranked.index("memory:often"), ranked.index("memory:far"))
        self.assertLess(ranked.index("memory:newer"), ranked.index("memory:far"))
        matched = turn_recall.Situation(position=(0.0, 64.0, 0.0), dimension="overworld",
                                        terms=turn_recall.situation_terms(failures=[("dig_down", None)]))
        self.assertEqual(turn_recall.choose([far, near, note], matched, NOW)[0].item.handle, "memory:note")

    def test_at_most_six_items_and_1200_characters(self):
        items = [_memory(f"memory:{i}", f"note {i}", point=[float(i), 64.0, 0.0]) for i in range(10)]
        self.assertEqual(len(turn_recall.choose(items, self.situation, NOW)), 6)
        long_items = [_memory(f"memory:{i}", "x" * 300, point=[float(i), 64.0, 0.0]) for i in range(6)]
        chosen = turn_recall.choose(long_items, self.situation, NOW)
        self.assertLessEqual(sum(len(entry.text) for entry in chosen) + 3 * (len(chosen) - 1), 1200)
        self.assertEqual([entry.item.handle for entry in chosen], [f"memory:{i}" for i in range(len(chosen))])
        self.assertLess(len(chosen), 6)


if __name__ == "__main__":
    unittest.main()
