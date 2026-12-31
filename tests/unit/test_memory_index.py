"""MEMORY: the index of the Agent's own memories, and write_memory's place."""
from minebot.app import memory_index
from minebot.app.memory import MemoryWorkspace, register_memory_tools
from minebot.app.runtime_records import MemoryKind, MemorySource
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.brain.registry import ToolRegistry

OVERWORLD = "minecraft:overworld"
SPOTS = [{"id": "overworld@100,64,0", "name": "Pond", "role": None, "dimension": OVERWORLD, "pos": [100, 64, 0]}]


def _workspace():
    workspace = MemoryWorkspace(RuntimeStateStore(":memory:"), RuntimeScope("server", "world", "Bot1"))
    workspace.place_of = lambda name: ((OVERWORLD, (100.0, 64.0, 0.0)) if name.casefold() == "pond" else None)
    workspace.place_names = lambda: ["Pond", "Base"]
    return workspace


def _write(workspace, title, **where):
    return workspace.write(kind=MemoryKind.REFLECTIVE, source=MemorySource.SELF_INFERRED, title=title,
                           content=title + " in full", **where)


def test_the_index_lists_the_agents_notes_newest_first_with_their_place_not_the_bodys():
    workspace = _workspace()
    _write(workspace, "first lesson")
    _write(workspace, "lava by the pond", dimension=OVERWORLD, point=(102.0, 40.0, 3.0))
    workspace.write(kind=MemoryKind.SPATIAL, source=MemorySource.OBSERVED, title="lava damage", content="lava damage here",
                    evidence_ref="body:lava", dimension=OVERWORLD, point=(0.0, 64.0, 0.0))
    workspace.write(kind=MemoryKind.REFLECTIVE, source=MemorySource.OBSERVED, title="the Body's", content="x",
                    evidence_ref="body:death")
    found, total = workspace.recent(memory_index.INDEX_KINDS, memory_index.INDEX_READ)
    text = memory_index.memory_section(found, total, SPOTS, 0.0)
    lines = text.splitlines()
    assert lines[0] == memory_index.HEADING and total == 2
    assert {line.split(";")[0] for line in lines[1:]} == {"- lava by the pond (at “Pond”)", "- first lesson"}


def test_the_index_keeps_within_its_limit_and_says_how_many_more():
    workspace = _workspace()
    for index in range(60):
        _write(workspace, f"lesson {index} " + "x" * 80)
    found, total = workspace.recent(memory_index.INDEX_KINDS, memory_index.INDEX_READ)
    text = memory_index.memory_section(found, total, SPOTS, 0.0)
    assert len(text) <= memory_index.MEMORY_SECTION_CHARS
    shown = len(text.splitlines()) - 2
    assert text.splitlines()[-1] == f"- {60 - shown} more: search_memory"


def test_write_memory_with_a_place_keeps_it_at_the_place_and_an_unknown_name_lists_the_closest():
    workspace = _workspace()
    registry = ToolRegistry()
    register_memory_tools(registry, workspace)
    write = registry.get("write_memory").callable
    done = write({"kind": "reflective", "source": "self_inferred", "title": "deep water", "content": "x",
                  "place": "pond"})
    assert done.success and done.metrics["point"] == [100.0, 64.0, 0.0]
    wrong = write({"kind": "reflective", "source": "self_inferred", "title": "t", "content": "x", "place": "Pondd"})
    assert not wrong.success and "closest: Pond" in wrong.metrics["error"]


def test_explicit_memory_geometry_does_not_require_a_second_entry_in_the_place_book():
    workspace = _workspace()
    registry = ToolRegistry()
    register_memory_tools(registry, workspace)
    write = registry.get("write_memory").callable
    data = dict(kind="spatial", source="self_inferred", title="East camp", content="the furnace",
                place="east camp", point=[397, 68, -64], dimension=OVERWORLD)
    done = write(data)
    assert done.success and done.metrics["point"] == data["point"]
    assert not workspace.place_of("east camp")
    assert data["place"] == "east camp"
    # A name that *does* exist mustn't overwrite an explicit region, either.
    del data["point"]
    data.update(place="Pond", title="East mine", region=[206, 20, -51, 220, 33, -40])
    done = write(data)
    assert done.success and done.metrics["region"] == data["region"]


def test_new_spatial_memory_uses_the_world_in_this_request_and_edits_keep_the_record_world():
    workspace = _workspace()
    registry = ToolRegistry()
    seen = [OVERWORLD]
    register_memory_tools(registry, workspace, dimension_seen=lambda: seen[0])
    write = registry.get("write_memory").callable
    data = dict(kind="spatial", source="observed", title="East mine", content="the furnace",
                evidence_ref="observation:1", point=[213, 25, -49])
    done = write(data)
    assert done.success and done.metrics["dimension"] == OVERWORLD
    assert "dimension" not in data
    seen[0] = "minecraft:the_nether"
    updated = registry.get("update_memory").callable({
        "memory_id": done.metrics["memory_id"], "expected_revision": done.metrics["revision"],
        "point": [213, 25, -48]})
    assert updated.success and updated.metrics["dimension"] == OVERWORLD
    assert write(dict(data, dimension=OVERWORLD, title="old mine")).metrics["dimension"] == OVERWORLD
    assert write(dict(data, title="new tunnel")).metrics["dimension"] == seen[0]
    named = write({k: v for k, v in dict(data, place="pond", title="by the pond").items() if k != "point"})
    assert named.success and named.metrics["dimension"] == OVERWORLD and named.metrics["point"][0] == 100
    seen[0] = None
    unknown = write(data)
    assert not unknown.success and "dimension" in unknown.metrics["error"]
    assert not write(dict(data, evidence_ref="", dimension=OVERWORLD)).success
