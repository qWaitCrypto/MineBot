"""Every frame's words and options around a ladder item's endings are byte-identical
to the golden file (written with --write-golden from this code; a change to it
is a change of what Decision and the Agent's plan read, said in the commit).

Covered: idle frames of the checked-conditions fixtures and of a project log
with every kind of ending; result, running and after-protection options."""
import copy
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import LifeStore
from minebot.app.runtime_state import RuntimeScope

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LIFE = json.loads((FIXTURES / "checked_conditions_life.json").read_text(encoding="utf-8"))
FRAMES = json.loads((FIXTURES / "checked_conditions_frames.json").read_text(encoding="utf-8"))
GOLDEN_PATH = FIXTURES / "ladder_endings_golden.json"
WALK = {"code": "collect_resource(item='logs', count=8)", "timeout_s": 600}
# The Body's default items, each offered by its own condition and ending; the
# Agent's own items are offered one at a time, as its queue (test_agent_queue.py).
LIFE["projects"] = [{**item, "owner": "body"} for item in LIFE["projects"]]
PROJECTS = [
    {"id": "wood", "status": "active", "program": WALK, "intent": "at least 8 oak_log are in the inventory",
     "when": "it is daytime"},
    {"id": "ore", "status": "active", "program": WALK, "intent": "at least 3 raw_copper are in the inventory"},
    {"id": "fence", "status": "active", "program": WALK, "intent": "a fence closes the field"},
    {"id": "taken", "status": "active", "program": WALK, "intent": "a stone_pickaxe is in the inventory"},
    {"id": "rest", "status": "active", "program": WALK, "intent": "The Body has slept in its own bed."},
    {"id": "old", "status": "active", "program": WALK, "intent": "a chest stands at home"},
    {"id": "torch", "status": "active", "program": WALK, "intent": "8 torch are in the inventory"},
    {"id": "logs", "status": "active", "standing": True, "program": WALK, "intent": "logs are in the chest"},
    {"id": "food", "status": "active", "program": WALK, "intent": "at least 4 cooked_beef are in the inventory"},
]
PROJECTS = [{**item, "owner": "body"} for item in PROJECTS]
HERE = [10.5, 64.0, -3.5]
HOLDS = {"oak_log": 2, "stone_pickaxe": 1}


# Rendering reads the clock at this whole second, so the ages the frames say
# do not depend on how long the test took.
NOW = float(int(time.time()))


def _at(seconds_ago):
    return datetime.fromtimestamp(NOW - seconds_ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _body(position, counts=None, start=None, change=None):
    return {"position": list(position), "start_position": list(start or position), "dimension": "minecraft:overworld",
            "inventory_counts": dict(HOLDS if counts is None else counts), "inventory_change": change or {}}


LOG = [
    ("wood", {"outcome": "needs_agent", "reason": None, **_body([-12.5, 64.0, -12.5]),
              "stopped_at": {"node": "work", "tool": "collect_resource", "why": "decision_call_agent"}}),
    ("ore", {"outcome": "blocked", "reason": "control_unknown", **_body(HERE)}),
    ("fence", {"outcome": "cancelled", "reason": "generation_invalidated:reflex_cancel", **_body([40.5, 64.0, 2.5])}),
    ("taken", {"outcome": "cancelled", "reason": "reflex_take_control", **_body([40.5, 64.0, 2.5])}),
    ("rest", {"outcome": "put_down", **_body(HERE, {"oak_log": 1, "stone_pickaxe": 1})}),
    ("old", {"outcome": "needs_agent"}),
    ("torch", {"outcome": "completed", **_body([0.5, 64.0, 0.5])}),
    ("logs", {"outcome": "completed", **_body(HERE)}),
]


def _store(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LifeBot"))
    for index, (project, row) in enumerate(LOG):
        activity = f"activity-{project}-{index}"
        store.record_project_event(project, "started", who="decision", activity_id=activity)
        store.record_project_result(project, {"activity_id": activity, "at": _at(300 - index), "duration_s": 20.0,
                                              **{key: value for key, value in row.items() if value is not None}})
    return store


def _loop(store):
    runtime = SimpleNamespace(decision_client=SimpleNamespace(),
                              trace=SimpleNamespace(emit=lambda *a, **k: None), notify_reflex_fact=lambda fact: None)
    loop = BodyLoop(runtime)
    loop.current_life_profile = lambda: {"projects": PROJECTS}
    loop._life_store = store
    return loop


def _idle(facts):
    """The idle frame's words and the options its answer binds to."""
    options = rq.idle_options(facts)
    return {"state": rq.idle_state(facts, options), "options": options}


def _idle_from_log(tmp_path):
    loop = _loop(_store(tmp_path))
    said = {}
    for name, extra in (("here", {}), ("moved", {"position": [30.5, 64.0, 9.5]}),
                        ("other_items", {"inventory": {"oak_log": 9}}), ("dusk", {"time": 12500})):
        facts = {"position": list(HERE), "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
                 "food": 20, "oxygen": 300, "inventory": dict(HOLDS), **extra}
        framed = loop._frame({"facts": facts})["facts"]
        said[name] = _idle(framed)
    return said


def _ladder_frames():
    said = {}
    for name, facts in FRAMES.items():
        framed = {**copy.deepcopy(facts), "life_profile": copy.deepcopy(LIFE)}
        said[f"idle/{name}"] = _idle(framed)
        for label, result, unchanged in (
                ("failed_same", {"success": False, "reason": "no_path"}, True),
                ("failed_moved", {"success": False, "reason": "no_path"}, False),
                ("refused", {"success": False, "reason": "missing_item", "canRetry": False}, True),
                ("succeeded_same", {"success": True, "reason": "ok"}, True),
                ("succeeded", {"success": True, "reason": "ok"}, False)):
            for next_call in ("", "store_items"):
                options = rq.frame_options(tool="collect_resource", params={"item": "logs"}, intent="logs",
                                           facts=framed, running=False, result=result, next_call=next_call,
                                           unchanged=unchanged)
                said[f"result/{name}/{label}/{next_call}"] = options
        running = rq.frame_options(tool="collect_resource", params={"item": "logs"}, intent="logs", facts=framed,
                                   running=True)
        said[f"running/{name}"] = running
        said[f"project/{name}"] = list(rq.project_frame({"agent_intent": "x"}, running, framed))
        for original in ("", "collect_resource(item=logs)"):
            said[f"after/{name}/{original}"] = rq.after_default_options(
                original_call=original, intent="logs", default_call="scoop_water()", result={"success": True},
                facts=framed, protective_choice="scoop_water")
        said[f"set_aside/{name}"] = rq.set_aside_option("Do not repeat it")
    return said


def render_all(tmp_path):
    with patch("time.time", return_value=NOW):
        said = {f"log/{key}": value for key, value in _idle_from_log(tmp_path).items()}
        said.update(_ladder_frames())
    return {key: json.dumps(value, ensure_ascii=False, sort_keys=False) for key, value in said.items()}


def test_ladder_endings_are_byte_identical_to_the_golden(tmp_path):
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    rendered = render_all(tmp_path)
    assert sorted(rendered) == sorted(golden)
    for key in golden:
        assert rendered[key] == golden[key], key


if __name__ == "__main__" and sys.argv[1:] == ["--write-golden"]:
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        GOLDEN_PATH.write_text(json.dumps(render_all(Path(folder)), ensure_ascii=False, indent=1) + "\n",
                               encoding="utf-8")