"""PLACES: one line a place, the Agent's words beside the Body's own record."""
from minebot.app.home_view import NO_PLACES, PLACES_SECTION_CHARS, expedition_facts, place_index, places_section
from minebot.app.life_profile import LifeStore, legacy_site_places, register_life_tools
from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_agent_runtime
from minebot.app.runtime_state import RuntimeScope
from minebot.app.world_record import WorldRecord
from minebot.brain.context import AgentContext
from minebot.brain.context_compiler import CONTEXT_PROFILES, compile_context
from minebot.brain.registry import ToolRegistry
from tests.unit.test_agent_a6_runtime import RuntimeBody

NOW = 1_000_000.0
OVERWORLD = "minecraft:overworld"
NETHER = "minecraft:the_nether"
HOME = {"pos": [100, 64, 100], "name": "the clearing house", "dimension": OVERWORLD,
        "area": {"from": [95, 60, 95], "to": [110, 75, 110]},
        "storage": [{"pos": [101, 64, 99], "holds": ["cobblestone", "*_log"], "note": "by the door"},
                    {"pos": [102, 64, 99], "holds": ["iron_ingot"]}]}
OVERWORLD_HERE = {"dimension": "minecraft:overworld", "pos": [100.5, 64.0, 130.2]}


def chest(pos, items, *, t=NOW - 600, complete=True, dimension=OVERWORLD, **extra):
    return {"dimension": dimension, "pos": pos, "block": "chest", "items": items, "complete": complete,
            "looked": {"t": t, "source": "read_container"}, "t": t, **extra}


def world(*places, respawn=None, spawn=None, portals=(), marks=(), sights=()):
    return {"places": list(places), "respawn": respawn, "world_spawn": spawn, "portals": list(portals),
            "marks": list(marks), "sights": list(sights)}


def marks(tmp_path, home=None, camps=()):
    record = WorldRecord(tmp_path / "marks.world.jsonl")
    if home is not None:
        record.mark_places(legacy_site_places({"home": home}))
    if camps:
        record.mark_places(legacy_site_places({"outposts": list(camps)}))
    return record.marks()


def lines_of(text):
    return text.splitlines()


def test_without_any_place_the_section_is_one_sentence():
    assert places_section(world(), here=OVERWORLD_HERE, now=NOW) == NO_PLACES


def test_the_home_comes_first_by_its_name_with_the_way_from_here_and_who_noted_it(tmp_path):
    text = places_section(world(chest([400, 64, 100], {"coal": 3}),
                                marks=marks(tmp_path, {**HOME, "note": "the hut by the lake"})),
                          here=OVERWORLD_HERE, now=NOW)
    lines = lines_of(text)
    assert lines[0].startswith("PLACES (")
    assert lines[2].startswith("- home “the clearing house” (100, 64, 100): 30 blocks north; noted by you ")
    assert lines[2].endswith("; use: the hut by the lake.")


def test_a_container_says_its_stock_as_counted_how_long_ago_what_it_is_for_and_whose_site(tmp_path):
    items = {f"item_{index}": index + 1 for index in range(10)}
    text = places_section(world(chest([101, 64, 99], items, complete=False), marks=marks(tmp_path, HOME)),
                          here=OVERWORLD_HERE, now=NOW)
    assert ("- chest (101, 64, 99) at “the clearing house”: 31 blocks north; item_9 10, item_8 9, item_7 8, item_6 7, "
            "item_5 6, item_4 5, item_3 4, item_2 3 and 2 more kinds (not every slot read), counted 10m ago; for "
            "cobblestone, *_log; seen 10m ago; note from just now: by the door.") in text
    # A container the Agent marked and the Body never looked into.
    assert "- container (102, 64, 99) at “the clearing house”: 31 blocks north; not counted yet; for iron_ingot; noted by you" \
        in text


def test_unnamed_places_follow_the_named_ones_nearest_first_and_other_dimensions_go_through_a_known_portal(tmp_path):
    portal = {"from": {"dimension": OVERWORLD, "pos": [120, 64, 130]}, "to": {"dimension": NETHER, "pos": [15, 70, 12]},
              "t": NOW - 100}
    places = [chest([400, 64, 130], {"coal": 3}), chest([130, 64, 130], {"stone": 1}),
              chest([5, 70, 5], {"netherrack": 9}, dimension=NETHER),
              {**chest([150, 64, 100], {}), "gone": {"t": NOW, "reason": "the block there is air now"}}]
    text = places_section(world(*places, portals=[portal], marks=marks(tmp_path, HOME)), here=OVERWORLD_HERE, now=NOW)
    order = [line.split(":")[0] for line in lines_of(text)[2:]]
    assert order[0].startswith("- home “the clearing house”")
    assert order.index("- portal (120, 64, 130)") < order.index("- chest (130, 64, 130)") \
        < order.index("- chest (400, 64, 130)") < order.index("- chest (5, 70, 5)")
    assert ("- chest (5, 70, 5): in the Nether, via the portal (120, 64, 130), then 12 blocks; netherrack 9, "
            "counted 10m ago; seen 10m ago.") in text
    assert "- portal (120, 64, 130): 20 blocks east; leads to (15, 70, 12) in the Nether; seen 1m ago." in text
    assert "gone just now (the block there is air now)" in text
    # Without a portal from here the line says so, and never guesses a way.
    nether_only = places_section(world(chest([5, 70, 5], {"netherrack": 9}, dimension=NETHER)), here=OVERWORLD_HERE,
                                 now=NOW)
    assert "- chest (5, 70, 5): in the Nether, no portal known from here;" in nether_only


def test_what_the_body_saw_on_the_way_is_the_nearest_of_each_kind_and_the_rest_are_counted():
    sights = [{"what": "lava", "dimension": OVERWORLD, "pos": [100, 40, 0], "t": NOW - 780, "count": 1},
              {"what": "lava", "dimension": OVERWORLD, "pos": [-200, 40, 0], "t": NOW - 780, "count": 1},
              {"what": "cow", "dimension": OVERWORLD, "pos": [0, 64, 40], "t": NOW - 60, "count": 3},
              {"what": "iron_ore", "dimension": OVERWORLD, "pos": [0, 30, -50], "t": NOW - 60, "count": 1,
               "gone": {"t": NOW, "reason": "mined"}}]
    text = places_section(world(sights=sights), here={"dimension": OVERWORLD, "pos": [0, 64, 0]}, now=NOW)
    assert "- lava (100, 40, 0): 100 blocks east, 24 down; seen 13m ago." in text
    assert "- cow (3) (0, 64, 40): 40 blocks south; seen 1m ago." in text
    assert "(-200, 40, 0)" not in text and "iron" not in text
    assert lines_of(text)[-1] == "- 1 more places: read_life places"


def test_the_section_stays_within_its_budget_and_says_how_many_more_there_are(tmp_path):
    stored = {f"item_{index}": 64 for index in range(12)}
    many = [chest([1000 + index, 64, 1000], stored) for index in range(80)]
    text = places_section(world(*many, marks=marks(tmp_path, HOME)), here=OVERWORLD_HERE, now=NOW)
    assert len(text) <= PLACES_SECTION_CHARS
    shown = sum(1 for line in lines_of(text) if line.startswith("- chest (10"))
    assert 5 <= shown < 80
    assert lines_of(text)[-1] == f"- {83 - 1 - 2 - shown} more places: read_life places"


def test_the_respawn_line_and_what_players_said_stay_in_the_section():
    spawn = {"dimension": OVERWORLD, "pos": [0, 70, 0]}
    belongings = [{"owner": "qwait", "pos": [150, 64, 100], "dimension": OVERWORLD, "said_by": "qwait",
                   "said_at": "2026-10-28T20:00:00Z"}]
    text = places_section(world(spawn=spawn), here=OVERWORLD_HERE, now=NOW, profile={"belongings": belongings})
    assert ("- Respawn: the Body has seen no bed or anchor set as your respawn point; if respawning, you return to the world "
            "spawn (0, 70, 0) in the overworld.") in text
    assert "  - (150, 64, 100) in the overworld: qwait's, qwait said (2026-10-28T20:00:00Z)." in text
    bed = {"dimension": OVERWORLD, "pos": [105, 64, 105], "block": "white_bed", "t": NOW - 7200}
    text = places_section(world(bed, respawn={**bed, "block": "white_bed"}), here=OVERWORLD_HERE, now=NOW)
    assert "- white_bed (105, 64, 105): 25 blocks north; your respawn point; seen 2h00m ago." in text


def test_consequence_facts_join_respawn_loss_storage_and_portal_distances(tmp_path):
    portal = {"from": {"dimension": OVERWORLD, "pos": [120, 64, 100]},
              "to": {"dimension": NETHER, "pos": [15, 70, 12]}}
    facts = expedition_facts(
        world(chest([101, 64, 99], {"cobblestone": 70, "iron_ingot": 5}),
              respawn={"dimension": OVERWORLD, "pos": [105, 64, 105], "block": "white_bed"},
              portals=[portal]),
        here={"dimension": OVERWORLD, "pos": [130, 64, 130],
              "inventory_counts": {"iron_pickaxe": 1, "cobblestone": 40, "bread": 3},
              "inventory_complete": True},
        profile={"home": HOME},
    )
    assert facts[0] == ("Respawn is the white_bed at (105, 64, 105) in the overworld; it is 35 blocks from here, "
                        "7 blocks from home, 16 blocks from the nearest known portal.")
    assert facts[1] == ("Carried now: cobblestone 40, bread 3, iron_pickaxe 1.")
    assert "The 1 container at home held, as last looked into: cobblestone 70, iron_ingot 5" in facts[2]
    assert facts[3] == ("The portal at (120, 64, 100) in the overworld is 20 blocks from home and 16 blocks from "
                        "the respawn point.")
    assert all("\n" not in sentence for sentence in facts)


def test_expedition_priorities_follow_counted_goals_without_assuming_a_use_or_a_storage_policy():
    # Each category has room to show a representative even when one has many large stacks.
    woods = ("oak", "birch", "acacia", "jungle", "spruce", "dark_oak", "cherry", "mangrove")
    logs = {f"{wood}_log": 30 for wood in woods}
    bag = {**logs, "comparator": 1, "blaze_rod": 1}
    held = {**OVERWORLD_HERE, "inventory_counts": dict(bag)}
    recorded = world(chest([101, 64, 99], {**logs, "comparator": 2}))

    def goal(item, status="active", **what):
        return {"status": status, "measure": {"count": item, "target": 6, **what}}

    def read(*projects):
        return expedition_facts(recorded, here=held, profile={"projects": list(projects)})

    assert "blaze_rod" not in read()[0]
    carried, stored = read(goal("logs"), goal("minecraft:blaze_rod", "paused"))
    assert "blaze_rod 1" in carried and "comparator" not in carried and "2 more kinds" in carried
    assert "blaze_rod" not in stored
    carried, stored = read(goal("comparator"), goal("blaze_rod", "done"))
    assert "comparator 1" in carried and "comparator 2" in stored and "blaze_rod" not in carried
    assert read(goal("comparator", box=[[1, 2, 3], [4, 5, 6]])) == read()
    rule = {"all": [{"hunger": {"at_least": 18}}, {"item": "comparator", "at_least": 1}]}
    assert "comparator 1" in read({"measure": {"holds": rule}})[0]
    assert held["inventory_counts"] == bag


def test_places_only_adds_consequence_facts_when_the_current_inventory_is_known(tmp_path):
    text = places_section(world(marks=marks(tmp_path, HOME)), here=OVERWORLD_HERE, now=NOW)
    assert "Carried now" not in text
    text = places_section(
        world(marks=marks(tmp_path, HOME)),
        here={**OVERWORLD_HERE, "inventory_counts": {"bread": 2}, "inventory_complete": True},
        profile={"home": HOME}, now=NOW)
    assert "Carried now: bread 2." in text
    assert "The Body has not looked into any container at home" in text


def test_the_index_gives_each_place_the_body_or_the_agent_recorded_once_by_id(tmp_path):
    portal = {"from": {"dimension": OVERWORLD, "pos": [120, 64, 100]}, "to": {"dimension": NETHER, "pos": [15, 70, 12]},
              "t": NOW - 100, "first_t": NOW - 900}
    memory = {"memory_id": "m1", "title": "nether fortress", "excerpt": "blaze spawner on the west bridge",
              "dimension": NETHER, "point": [200, 70, -40], "created_at": "2001-09-09T01:46:40Z"}
    index = place_index(world(chest([101, 64, 99], {"stone": 2}), portals=[portal], marks=marks(tmp_path, HOME)),
                        memories=[memory])
    by_id = {place["id"]: place for place in index}
    assert by_id["overworld@101,64,99"]["stock"] == {"items": {"stone": 2}, "counted_at": NOW - 600, "complete": True}
    assert by_id["overworld@101,64,99"]["recorded_by"] == "body" and by_id["overworld@101,64,99"]["holds"]
    assert by_id["overworld@120,64,100"]["link"] == "the_nether@15,70,12"
    assert by_id["the_nether@15,70,12"]["link"] == "overworld@120,64,100"
    assert by_id["the_nether@15,70,12"]["recorded_at"] == NOW - 900
    assert by_id["overworld@100,64,100"]["role"] == "home" and by_id["overworld@100,64,100"]["recorded_by"] == "agent"
    fortress = by_id["the_nether@200,70,-40"]
    assert (fortress["name"], fortress["use"], fortress["recorded_by"], fortress["recorded_at"]) == \
        ("nether fortress", "blaze spawner on the west bridge", "agent", 1_000_000_000.0)


def test_read_life_with_view_places_returns_the_whole_index(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("server", "world", "Bot1"))
    store.update({"places": [{"at": [3, 64, 4], "name": "camp", "role": "home"}]}, expected_revision=0, reason="a home")
    registry = ToolRegistry()
    register_life_tools(registry, store, memories=lambda: [])
    result = registry.get("read_life").callable({"view": "places"})
    places = result.metrics["places"]
    assert [(place["id"], place["role"], place["name"], place["recorded_by"]) for place in places] == \
        [("overworld@3,64,4", "home", "camp", "agent")]


def test_the_agent_context_carries_places_after_the_ladder():
    context = AgentContext(system_prompt="SP", goal_text="", language="English")
    context.observe_ladder("LADDER (your plan): - empty")
    context.observe_home(NO_PLACES)
    for profile in ("full", "social"):
        text = compile_context(profile, context.snapshot_facts()).text
        assert text.index("LADDER (your plan)") < text.index(NO_PLACES)
    assert "home" not in CONTEXT_PROFILES["terse"]


def test_the_composed_runtime_refreshes_places_every_model_call(tmp_path):
    life = LifeStore(tmp_path, RuntimeScope("server", "world", "Bot1"))
    parts = build_phase1_agent_runtime(body=RuntimeBody(), goal_text="", model_provider=None,
                                       config=Phase1RuntimeConfig(life_store=life))
    assert NO_PLACES in compile_context("full", parts.context.snapshot_facts()).text
    life.update({"places": [{"at": [3, 64, 4], "name": "camp", "role": "home"}]}, expected_revision=0, reason="a home")
    parts.runtime.last_known_body_state = {"dimension": "minecraft:overworld", "pos": [3.5, 64.0, 10.5]}
    for refresh in parts.runtime.context_refreshers:
        refresh(parts.context)
    text = compile_context("full", parts.context.snapshot_facts()).text
    assert "- home “camp” (3, 64, 4): 6 blocks north; noted by you" in text
    assert "HOME" not in text and "SEEN ON THE WAY" not in text
