"""A protective act always runs in a protection episode: ordinary work started outside one (an idle life act) whose
act a running frame turns protective opens E through the shared entry (_open_episode) and holds it until its acts
end; protection started as such acts in the E its transaction opened, with no second one."""
import asyncio

from minebot.app import reflex_question as rq
from tests.unit.test_result_protection_boundaries import GUARD_S, Harness

ZOMBIE = {"id": "z1", "type": "minecraft:zombie", "name": "Zombie", "hostile": True, "dist": 2, "pos": [12, 64, 10]}
FACTS = {"position": [10.5, 64, 10.5], "health": 14, "food": 20, "oxygen": 300, "selected_item": "iron_sword",
         "inventory": {"oak_log": 4}, "nearby_entities": [ZOMBIE]}
ENGAGE = ("engage_entity", {"target": "z1"})
MOVE_AWAY = ("move_away", {"from_hostiles": True})
DONE = {"success": True, "reason": "done", "metrics": {}}


def _loop(redirect_to=None):
    """A real BodyLoop whose acts end at once; the first act's running frame switches to redirect_to."""
    h = Harness()
    loop, ran = h.loop, []

    async def run_tool(tool, _callback, _tool_arg, arguments, *_args, **kwargs):
        ran.append((tool.name, kwargs.get("claim_holder"), loop.protection_episode() is not None))
        if redirect_to is not None and len(ran) == 1:
            loop._protective_redirect = redirect_to
        return DONE

    h.runtime.run_tool = run_tool
    h.runtime.registry.get = lambda name: type("Tool", (), {"name": name})()
    loop._latest_facts = dict(FACTS)
    return h, loop, ran


def _phases(h):
    return [facts["phase"] for event, facts in h.events if event == "protection_episode"]


def test_a_life_act_a_running_frame_turns_protective_runs_its_protection_in_an_episode():
    switch = rq.FrameChoice("move_away", "p", bound_act=MOVE_AWAY,
                            evidence={"danger": "facts", "harmed": False, "reaching": ["zombie"]})
    h, loop, ran = _loop(redirect_to=switch)
    life = rq.FrameChoice("engage", "q", bound_act=ENGAGE)

    async def run():
        task = asyncio.create_task(loop._execute_protection(life, call_id="reflex-life-1", life_intent="fight"))
        await asyncio.wait_for(task, GUARD_S)
        await asyncio.sleep(0)

    asyncio.run(run())
    # The ordinary act ran as life, outside E; its protective switch ran as threat inside E, which ended with the work.
    assert ran == [("engage_entity", "life", False), ("move_away", "threat", True)]
    assert _phases(h) == ["begin", "end"]
    assert loop.protection_episode() is None


def test_protection_started_as_such_acts_in_the_episode_its_transaction_opened():
    h, loop, ran = _loop()
    answer = rq.FrameChoice("move_away", "p", bound_act=MOVE_AWAY, evidence={"danger": "facts", "harmed": True})

    async def run():
        task = loop._transaction(loop._execute_protection(answer, call_id="act-1"), "move_away", protective=True)
        await asyncio.wait_for(task, GUARD_S)
        await asyncio.sleep(0)

    asyncio.run(run())
    assert ran == [("move_away", "threat", True)]
    assert _phases(h) == ["begin", "end"]
