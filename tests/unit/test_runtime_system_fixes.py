"""System-level Agent runtime tests: withheld acts, protection handoff, effort routing, and cooperative loops."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from minebot.app import act_frame, body_program, commit_next
from minebot.app.body_loop import BodyLoop
from minebot.app.effort_routing import EffortRouter, SHORT, choose_effort
from minebot.app.runner import AgentRuntime


class _DummyTrace:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def emit(self, event: str, **fields: object) -> None:
        self.events.append((event, dict(fields)))


def test_act_frame_drops_withheld_production_choices():
    facts = {
        "position": [105.0, 76.0, -37.0],
        "health": 2.0,
        "food": 15,
        "selected_item": "bow",
        "inventory": {"bow": 1, "arrow": 40, "iron_sword": 1, "cooked_beef": 20},
        # The Agent's posture lets the reflex fight, so melee and shoot are offered before withholding.
        "posture": {"meet_threats": "fight"},
        "nearby_entities": [
            {"id": "blaze-1", "type": "blaze", "name": "Blaze", "hostile": True,
             "pos": [109.0, 76.0, -37.0], "distance": 4.0, "in_sight": False},
        ],
    }
    base = act_frame.frame(facts, {})
    assert "shoot" in base.request["questions"]["act"]["criteria"]
    assert "eat" in base.request["questions"]["act"]["criteria"]

    # Withholding the production choice "ranged" must remove "shoot" from Decision's criteria.
    filtered = act_frame.frame(facts, {}, withheld=("ranged",))
    criteria = filtered.request["questions"]["act"]["criteria"]
    assert "shoot" not in criteria
    assert "eat" in criteria
    assert "melee" in criteria
    assert "continue" in criteria

    # Withholding both "ranged" and "move_away" removes both cleanly.
    filtered_two = act_frame.frame(facts, {}, withheld=("ranged", "move_away"))
    criteria_two = filtered_two.request["questions"]["act"]["criteria"]
    assert "shoot" not in criteria_two
    assert "move_away" not in criteria_two
    assert "eat" in criteria_two


def test_protection_yields_to_fresh_agent_call_after_episode_asked_agent():
    trace = _DummyTrace()
    asked_at = time.monotonic()
    contexts = {"old-call": asked_at - 10.0, "new-call": asked_at + 0.05}
    manager = SimpleNamespace(pending_agent_call=lambda cid: {"context_at": contexts.get(cid)})
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = SimpleNamespace(trace=trace, reflex_manager=manager)
    episode = commit_next.Episode("ep-1", return_to=None, claim_id="c-1")
    episode.note_agent_asked(asked_at)
    loop._episode = episode
    loop._protection_running = None
    loop._waiting_for_calm = None

    async def run():
        # An older pre-ask call must NOT preempt protection.
        assert await loop.protection_yields("old-call") is False
        # A fresh call planned after protection asked the Agent MUST be yielded to.
        assert await loop.protection_yields("new-call") is True

    asyncio.run(run())
    assert any(
        ev == "protection_yields_to_agent" and f.get("reason") == "agent_asked_in_episode"
        for ev, f in trace.events
    )


def test_effort_routing_stays_short_while_protection_episode_is_open():
    rt = AgentRuntime.__new__(AgentRuntime)
    episode = commit_next.Episode("ep-open", return_to=None, claim_id="c-1")
    # Simulate the gap between two protective sub-actions: running_protection() is None,
    # yet the protection episode itself is still open.
    rt.body_loop = SimpleNamespace(
        running_protection=lambda: None,
        protection_episode=lambda: (("task",), {"tool": "ranged_attack"}),
        _episode=episode,
        last_death=lambda: None,
    )
    rt.work_now = lambda: "working"
    rt.life_store = None

    now = rt._body_now()
    assert now.protecting is True
    assert choose_effort(now).kind == SHORT

    # Even if protection_episode() returns None while _episode is still unresolved, stay SHORT.
    rt.body_loop = SimpleNamespace(
        running_protection=lambda: None,
        protection_episode=lambda: None,
        _episode=episode,
        last_death=lambda: None,
    )
    assert rt._body_now().protecting is True
    router = EffortRouter(rt._body_now, lambda: 0, lambda *_a, **_kw: None)
    assert router.request() == router.levels.short

    # Once the episode resolves, normal deep planning resumes when Body is working.
    episode.resolve("settled")
    assert rt._body_now().protecting is False


def test_body_program_tight_loop_yields_to_event_loop_and_throttles_cursor():
    code = (
        "total = 0\n"
        "for i in range(15):\n"
        "    for j in range(15):\n"
        "        total = total + 1\n"
    )
    parsed = body_program.parse_program(code)
    run_rec = body_program.ProgramRun(program_id="p-loop", intent="scan", code=code, timeout_s=5.0)
    cursors: list[int] = []
    other_task_ran = 0

    class _Host:
        def now(self) -> float:
            return time.monotonic()

    async def run():
        nonlocal other_task_ran
        done = False

        async def tick_counter():
            nonlocal other_task_ran
            while not done:
                other_task_ran += 1
                await asyncio.sleep(0)

        interp = body_program.Interpreter(
            parsed, run_rec, _Host(), {}, cursor=cursors.append,
        )
        bg = asyncio.create_task(tick_counter())
        try:
            await interp.run()
        finally:
            done = True
            await bg

    asyncio.run(run())
    assert run_rec.status == body_program.ProgramStatus.COMPLETED
    # The tight loop (225 iterations -> >450 AST nodes) yielded cooperatively several times.
    assert other_task_ran >= 3
    # Cursor updates were throttled well below the raw AST statement count (>450).
    assert len(cursors) < 100
