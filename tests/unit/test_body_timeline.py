"""The Agent sees how long prior work occupied the Body and how long turns took."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from minebot.app.ladder_view import ladder_section
from minebot.app.reflex_tools import ReflexManager


@pytest.fixture(autouse=True)
def _no_skill_floor(monkeypatch):
    # These tests read the low-water wake itself; the skill floor that answers
    # a dry ladder first is tested in test_ladder_floor.py.
    import minebot.app.body_loop as body_loop
    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())


PROGRAM = {"code": "collect_resource(item='logs', count=8)", "timeout_s": 60}


def test_a_turn_tells_the_pace_its_length():
    from minebot.app.runner import AgentRuntime
    from tests.unit.test_agent_runner_spine import (AgentContext, FakeBody, LifecycleController, ModeRuntime,
                                                    ProgressAuthority, ToolRegistry)

    class Result:
        final_output = "done"

        def to_input_list(self):
            return []

    async def scenario():
        async def runner(*_args, **_kwargs):
            await asyncio.sleep(0.1)
            return Result()

        runtime = AgentRuntime(body=FakeBody(), registry=ToolRegistry(),
                               agent_context=AgentContext(system_prompt="sys", goal_text="collect"),
                               lifecycle=LifecycleController(), mode_runtime=ModeRuntime(),
                               authority=ProgressAuthority(), runner_run=runner)
        runtime.reflex_manager = ReflexManager(runtime)
        try:
            await runtime.run_turn()
            assert runtime.reflex_manager.pace.turn_median() >= 0.1
            assert runtime.reflex_manager.body_timeline()["turn_median_s"] >= 0.1
        finally:
            await runtime.reflex_manager.close()

    asyncio.run(scenario())


def test_worked_since_counts_the_spans_after_the_given_time():
    manager = ReflexManager(SimpleNamespace())
    now = 1000.0
    manager._worked.extend([(900.0, 950.0), (960.0, 980.0)])
    assert manager.worked_since(940.0, now=now) == 30.0
    manager._busy_since = 990.0
    assert manager.worked_since(940.0, now=now) == 40.0
    assert manager.worked_since(None) is None


def _timeline_line(timeline, now, projects=()):
    record = {"profile": {"projects": list(projects)}}
    text = ladder_section(record, lambda item: {"state": "running", "since": now - 20}, timeline=timeline, now=now)
    return next(line for line in text.splitlines() if line.startswith("BODY TIMELINE"))


def test_the_timeline_says_how_long_the_previous_turns_work_lasted_and_its_turn_median():
    now = time.time()
    line = _timeline_line({"busy_since": now - 20, "runs": 1, "since_turn": now - 90, "worked_since_turn": 30.0,
                           "turn_median_s": 31.0}, now,
                          projects=[{"id": "work-3", "intent": "x", "status": "active", "program": PROGRAM}])
    assert "Since your previous turn began 1m30s ago, your programs held the Body for 30s." in line
    assert line.endswith(" Your recent turns took a median of 31s.")
    assert "median" not in _timeline_line({"idle_since": now - 5}, now)


def test_with_a_ledger_no_workable_need_is_the_deviation_in_place_of_low_water(tmp_path):
    from minebot.app.body_loop import BodyLoop
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope
    from tests.unit.test_body_loop import _runtime

    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LadderBot"))
    store.update_project("upsert", {"id": "a", "intent": "a", "program": PROGRAM, "where": {"item": "raw_iron"}},
                         expected_revision=0, reason="r")
    runtime, _trace, _decision = _runtime()
    woken, posted = [], []
    runtime.notify_reflex_fact = woken.append
    runtime.post_wake = posted.append
    runtime.agent_thinking = False
    runtime.reflex_manager = SimpleNamespace()
    loop = BodyLoop(runtime)
    loop.attach_life_store(store)
    # Its one need's where does not hold (no raw_iron is carried): no need can be worked on now.
    loop._frame({"facts": {"position": [0, 64, 0], "inventory": {}}})
    loop._frame({"facts": {"position": [0, 64, 0], "inventory": {}}})
    assert woken == []
    assert [row["kind"] for row in posted] == ["nothing_workable"]  # said once, through the wake channel
    assert "a: Its condition was checked and does not hold now" in posted[0]["fact"]
