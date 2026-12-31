"""Protection distinguishes escape attempts by the first step reported by the client.

The client says the first edge out of the Body's cell under escape.first_step, one mapping compared whole, with the
reading that moves every tick (first_step_left) beside it. Runs planned to different cells over one edge are one act
for the protection controller. A different first edge is a new action.
"""
import asyncio

from tests.unit.test_c10 import NO_HIT, STALLED, STUCK, _act, _in_episode, _loop, _rows

# As MineBotClientBody.escapeFact writes it: a free first step, then a destination behind it.
FIRST = {"from": [10, 64, 10], "to": [10, 65, 11], "movement": "MovementAscend", "start": "viable"}
TO_EAST = {**STUCK, "escape": {"budget_ticks": 40, "to": [16, 65, 11], "ticks": 28.0, "first_step": dict(FIRST),
                               "first_step_left": 1.31}}
TO_WEST = {**STUCK, "escape": {"budget_ticks": 40, "to": [4, 65, 11], "ticks": 30.0, "first_step": dict(FIRST),
                               "first_step_left": 0.87}}
SIDE = {**STUCK, "escape": {"budget_ticks": 40, "to": [16, 64, 10], "ticks": 26.0, "first_step_left": 1.0,
                            "first_step": {"from": [10, 64, 10], "to": [11, 64, 10], "movement": "MovementTraverse",
                                           "start": "viable"}}}


def test_shared_first_edge_from_the_client_is_one_act():
    h, loop, ended, _notes = _loop()

    async def body():
        await _act(loop, ended, "move_away", TO_EAST, STALLED, TO_EAST)
        await _act(loop, ended, "engage", TO_EAST, NO_HIT, TO_EAST)
        options = {"move_away": "run", "rule_2": "sprint away"}
        return (loop._without_failed_repeat(TO_WEST, dict(options), frame="result"),
                loop._without_failed_repeat(SIDE, dict(options), frame="result"))

    other_cell, other_edge = asyncio.run(_in_episode(loop, body)())
    # A timeout is not a blocked edge when the new client reading says viable.
    assert set(other_cell) == {"move_away", "rule_2"}
    assert set(other_edge) == {"move_away", "rule_2"}
    remembered = _rows(h, "protection_no_effect")
    assert [row["choice"] for row in remembered] == ["move_away", "engage"]
    assert remembered[0]["key"]["first_step"]["movement"] == "MovementAscend"
