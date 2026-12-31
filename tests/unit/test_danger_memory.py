import sqlite3
import tempfile
import unittest
from pathlib import Path

from minebot.app.memory import MemoryWorkspace
from minebot.app.recall import FanOutRecall, MemoryRecallSource
from minebot.app.runner import AgentRuntime
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.brain.recall import RecallQuery


class _Trace:
    def emit(self, *args, **kwargs):
        pass


class _Event:
    def __init__(self, name, data):
        self.name = name
        self.data = data


class DangerMemoryTests(unittest.TestCase):
    def setUp(self):
        self.store = RuntimeStateStore(":memory:")
        self.workspace = MemoryWorkspace(self.store, RuntimeScope("server", "world", "Bot1"))
        self.runtime = AgentRuntime.__new__(AgentRuntime)
        self.runtime.memory_workspace = self.workspace
        self.runtime.trace = _Trace()
        self.runtime._danger_memories_written = []

    def tearDown(self):
        self.store.close()

    def _later(self, runtime=None):
        """Move past the episode window: the next hurt is a new occurrence."""
        counted = (runtime or self.runtime)._danger_counted_at
        for key in counted:
            counted[key] -= 3600.0

    def _rows(self, center):
        return self.workspace.search({"query": "", "center": center, "radius": 4, "limit": 10})["results"]

    def test_death_writes_killer_and_spatial_recall_finds_it(self):
        event = _Event("death", {
            "position": [12.0, 64.0, -3.0],
            "dimension": "overworld",
            "hurt_source": {"name": "Zombie", "type": "zombie", "damage_type": "minecraft:mob_attack"},
        })
        self.runtime.record_body_event_memory(event)
        self.runtime.record_body_event_memory(event)
        rows = self.workspace.search({"query": "", "center": [12, 64, -3], "radius": 4, "limit": 10})["results"]
        self.assertEqual(len(rows), 1)
        self.assertIn("died here; killed by Zombie", rows[0]["excerpt"])
        # One death reported twice is one occurrence.
        self.assertEqual(rows[0]["occurrences"], 1)

        recalled = FanOutRecall([MemoryRecallSource(self.workspace)]).recall(
            RecallQuery(text="collect iron", center=(12, 64, -3), dimension="overworld")
        )
        self.assertTrue(any("died here; killed by Zombie" in item.projection["excerpt"] for item in recalled.items))

    def test_death_without_observed_killer_does_not_infer_nearest_hostile(self):
        self.runtime.record_body_event_memory(_Event("death", {
            "position": [12.0, 64.0, -3.0],
            "dimension": "overworld",
            "nearby_hostiles": {"nearest": {"type": "zombie"}},
        }))
        rows = self.workspace.search({"query": "", "center": [12, 64, -3], "radius": 4, "limit": 10})["results"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["excerpt"], "died here")

    def test_repeated_fire_damage_near_one_place_writes_one_memory(self):
        for position in ([0, 70, 0], [1, 70, 1], [2, 70, 0], [0, 70, 2]):
            self.runtime.record_body_facts_memory({
                "position": position,
                "dimension": "overworld",
                "health": 9,
                "health_before": 10,
                "on_fire": True,
            })
        rows = self.workspace.search({"query": "", "center": [0, 70, 0], "radius": 4, "limit": 10})["results"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["excerpt"], "fire damage here")
        # Four hurting frames of one stay in the fire are one occurrence.
        self.assertEqual(rows[0]["occurrences"], 1)

    def test_death_again_at_the_same_place_counts_and_keeps_the_latest_cause(self):
        self.runtime.record_body_event_memory(_Event("death", {
            "position": [12.0, 64.0, -3.0], "dimension": "overworld", "hurt_source": {"name": "Zombie"},
        }))
        self._later()
        self.runtime.record_body_event_memory(_Event("death", {
            "position": [13.0, 64.0, -2.0], "dimension": "overworld", "hurt_source": {"name": "Skeleton"},
        }))
        self._later()
        self.runtime.record_body_event_memory(_Event("death", {
            "position": [12.5, 64.0, -3.5], "dimension": "overworld", "hurt_source": {"name": "Skeleton"},
        }))
        rows = self._rows([12, 64, -3])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["occurrences"], 3)
        self.assertEqual(rows[0]["excerpt"], "died here; killed by Skeleton")

    def test_a_later_stay_in_the_fire_is_a_new_occurrence(self):
        frame = {"position": [0, 70, 0], "dimension": "overworld", "health": 9, "health_before": 10, "on_fire": True}
        self.runtime.record_body_facts_memory(frame)
        self.runtime.record_body_facts_memory(frame)
        self._later()
        self.runtime.record_body_facts_memory({**frame, "position": [1, 70, 1]})
        rows = self._rows([0, 70, 0])
        self.assertEqual([(row["excerpt"], row["occurrences"]) for row in rows], [("fire damage here", 2)])

    def test_a_new_process_counts_onto_the_stored_memory(self):
        death = _Event("death", {"position": [40.0, 30.0, 40.0], "dimension": "overworld"})
        self.runtime.record_body_event_memory(death)
        restarted = AgentRuntime.__new__(AgentRuntime)
        restarted.memory_workspace = self.workspace
        restarted.trace = _Trace()
        restarted._danger_memories_written = []
        restarted.record_body_event_memory(death)
        rows = self._rows([40, 30, 40])
        self.assertEqual([(row["excerpt"], row["occurrences"]) for row in rows], [("died here", 2)])

    def test_the_same_cell_further_than_four_blocks_counts_instead_of_failing(self):
        # (6, 64, 6) and (9.9, 64, 9.9) round to one 4-block cell but are 5.5 apart.
        frame = {"dimension": "overworld", "health": 4, "health_before": 10, "hurt_source": {"damage_type": "fall"}}
        self.runtime.record_body_facts_memory({**frame, "position": [6.1, 64, 6.1]})
        self._later()
        self.runtime.record_body_facts_memory({**frame, "position": [9.9, 64, 9.9]})
        rows = self.workspace.search({"query": "", "center": [8, 64, 8], "radius": 8, "limit": 10})["results"]
        self.assertEqual([(row["excerpt"], row["occurrences"]) for row in rows], [("fall damage here", 2)])

    def test_a_note_the_agent_added_is_kept_while_counting(self):
        death = _Event("death", {"position": [0.0, 64.0, 0.0], "dimension": "overworld", "hurt_source": {"name": "Zombie"}})
        self.runtime.record_body_event_memory(death)
        row = self._rows([0, 64, 0])[0]
        self.workspace.update(row["memory_id"], expected_revision=row["revision"],
                              changes={"content": "died here; killed by Zombie. The cave mouth spawns them at night."})
        self._later()
        self.runtime.record_body_event_memory(death)
        record = self.workspace.read(row["memory_id"])
        self.assertEqual(record.occurrences, 2)
        self.assertEqual(record.content, "died here; killed by Zombie. The cave mouth spawns them at night.")

    def test_a_store_without_the_count_column_opens_and_counts_from_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runtime.sqlite3"
            store = RuntimeStateStore(path)
            workspace = MemoryWorkspace(store, RuntimeScope("server", "world", "Bot1"))
            from minebot.app.runtime_state import MemoryKind, MemorySource
            record = workspace.write(kind=MemoryKind.SPATIAL, source=MemorySource.OBSERVED, title="Death place",
                                     content="died here", evidence_ref="body:death", dimension="overworld",
                                     point=(1.0, 2.0, 3.0))
            store.close()
            connection = sqlite3.connect(path)
            connection.execute("ALTER TABLE memory_entries DROP COLUMN occurrences")
            connection.commit()
            connection.close()
            store = RuntimeStateStore(path)
            try:
                workspace = MemoryWorkspace(store, RuntimeScope("server", "world", "Bot1"))
                self.assertEqual(workspace.read(record.memory_id).occurrences, 1)
                self.assertEqual(workspace.record_occurrence(record.memory_id).occurrences, 2)
            finally:
                store.close()

    def test_damage_type_names_the_danger_and_mob_hits_are_not_places(self):
        self.runtime.record_body_facts_memory({
            "position": [5, 80, 5], "dimension": "overworld", "health": 14, "health_before": 20,
            "hurt_source": {"damage_type": "minecraft:fall"},
        })
        self.runtime.record_body_facts_memory({
            "position": [30, 64, 30], "dimension": "overworld", "health": 16, "health_before": 20,
            "on_fire": True, "hurt_source": {"type": "zombie", "damage_type": "minecraft:mob_attack"},
        })
        rows = self.workspace.search({"query": "", "center": [5, 80, 5], "radius": 4, "limit": 10})["results"]
        self.assertEqual([row["excerpt"] for row in rows], ["fall damage here"])
        rows = self.workspace.search({"query": "", "center": [30, 64, 30], "radius": 4, "limit": 10})["results"]
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
