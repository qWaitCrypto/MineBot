"""The Agent reads the soft scope in force in every request while it holds, and nothing once it ends."""
from minebot.app import body_constraints as bc
from minebot.app.runner import AgentRuntime


def test_the_live_context_says_the_scope_in_force_and_drops_it_when_it_ends():
    now = [0.0]
    store = bc.BodyConstraints(None, clock=lambda: now[0])
    runtime = object.__new__(AgentRuntime)
    runtime.body_constraints = store
    assert runtime._scope_line() is None
    store.apply({"add": {"night-cell": {"dimension": "overworld", "min": [1, 60, 2], "max": [1, 61, 2],
                                        "until": {"next_edge": "day"}, "timeout_s": 780}}}, 0, via="test")
    line = runtime._scope_line()
    assert line.startswith("SCOPE: ") and "night-cell" in line and '"next_edge": "day"' in line
    now[0] = 781.0
    store.expire({})
    assert runtime._scope_line() is None
