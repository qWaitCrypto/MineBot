"""A turn that ends with the Body idle and nothing holding it on purpose asks for one later turn, as a review:
60 s, then twice as long while the Body stays idle, at most 10 minutes; a scope, a stance, a review the Agent asked
for or work on the Body asks for none, and a review that comes due when the Body works or is held is dropped."""
from types import SimpleNamespace

from minebot.app import body_constraints as bc
from minebot.app import fact_view
from minebot.app import runner as runner_module
from tests.unit.test_wake_channel import make_runtime


class Handle:
    def cancel(self):
        pass


class Loop:
    def __init__(self):
        self.later = []

    def call_soon_threadsafe(self, fn):
        fn()

    def call_later(self, delay, fn):
        self.later.append((delay, fn))
        return Handle()


def idle_runtime():
    runtime, told, traced = make_runtime(thinking=False)
    runtime.fact_records.latest_view = {"needs": []}
    world = {"work": fact_view.WAITING, "rev": 3, "stance": None}
    runtime.work_now = lambda: world["work"]
    runtime._ledger_revision = lambda: world["rev"]
    runtime.body_constraints = bc.BodyConstraints(None, clock=lambda: 0.0)
    runtime.life_store = SimpleNamespace(profile=lambda: {})
    runtime.body_loop = SimpleNamespace(_stance_fact=lambda profile: world["stance"])
    loop = Loop()
    runtime.reflex_manager = SimpleNamespace(_loop=loop)
    return runtime, told, traced, world, loop


def end_turn(runtime):
    """What the runner does at every turn's end that concerns the Body staying."""
    runtime.agent_thinking = False
    runtime._tell_body_stays()
    runtime._arm_idle_review()
    runtime._body_stays_said = runtime._review_asked = False  # the next turn starts afresh


def fire(loop):
    delay, fn = loop.later.pop(0)
    fn()
    return round(delay)


def test_after_the_wait_said_the_body_stays_a_turn_ended_in_words_is_reviewed_every_60_s_while_idle():
    runtime, told, _, _, loop = idle_runtime()
    runtime.agent_thinking = True
    assert runtime.take_mid_turn_events() == runner_module.BODY_STAYS_NOTICE  # carried on the wait's result
    end_turn(runtime)  # the Agent said what it would do and started nothing
    runtime._arm_idle_review()  # a second turn end while one is pending arms nothing more
    assert [round(delay) for delay, _ in loop.later] == [60]
    assert fire(loop) == 60.0
    assert told[-1]["kinds"] == ["think_turn"]
    assert runner_module.IDLE_REVIEW_ABOUT in runtime.take_wake_input()
    end_turn(runtime)  # woken, it still gave the Body nothing
    # The interval does not grow while the Body stays idle.
    for _ in range(6):
        assert fire(loop) == runner_module.IDLE_REVIEW_S and told[-1]["kinds"] == ["think_turn"]
        end_turn(runtime)


def test_a_scope_a_stance_a_review_asked_for_or_work_on_the_body_asks_for_no_review():
    runtime, _, _, world, loop = idle_runtime()
    runtime.body_constraints.apply({"add": {"cell": {"dimension": "overworld", "min": [0, 60, 0], "max": [0, 61, 0],
                                                     "until": {"next_edge": "day"}, "timeout_s": 780}}}, 0, via="t")
    end_turn(runtime)
    assert loop.later == []

    runtime, _, _, world, loop = idle_runtime()
    world["stance"] = {"text": "sealed in a cell for the night", "at": "2026-12-14T10:00:00Z"}
    end_turn(runtime)
    assert loop.later == []

    runtime, _, _, world, loop = idle_runtime()
    runtime._review_asked = True
    runtime._tell_body_stays()
    runtime._arm_idle_review()
    assert loop.later == []

    runtime, _, _, world, loop = idle_runtime()
    world["work"] = fact_view.WORKING
    end_turn(runtime)
    assert loop.later == []


def test_a_review_due_when_the_body_works_or_is_held_is_dropped_and_the_count_starts_again():
    runtime, told, traced, world, loop = idle_runtime()
    end_turn(runtime)
    world["work"] = fact_view.WORKING  # the ladder took the Body before the review came due
    fire(loop)
    assert not any(fact["kinds"] == ["think_turn"] for fact in told)
    assert ("idle_review_dropped", {}) in traced
    world["work"] = fact_view.WAITING
    end_turn(runtime)
    assert round(loop.later[0][0]) == 60

    fire(loop)
    end_turn(runtime)
    assert round(loop.later[0][0]) == 60
    runtime.body_constraints.apply({"add": {"cell": {"dimension": "overworld", "min": [0, 60, 0], "max": [0, 61, 0],
                                                     "until": {"next_edge": "day"}, "timeout_s": 780}}}, 0, via="t")
    before = len(told)
    fire(loop)  # a scope came in the meantime: held on purpose
    assert len(told) == before


def test_a_ladder_the_agent_changed_starts_the_count_again():
    runtime, _, traced, world, loop = idle_runtime()
    end_turn(runtime)
    fire(loop)
    end_turn(runtime)
    assert traced[-1] == ("idle_review_armed", {"after_s": 60, "count": 2})
    fire(loop)
    world["rev"] = 4  # the Agent wrote its ladder; nothing on it can start yet
    end_turn(runtime)
    assert traced[-1] == ("idle_review_armed", {"after_s": 60, "count": 1})


def test_every_turn_end_arms_the_idle_review_after_saying_the_body_stays():
    import inspect

    source = inspect.getsource(runner_module.AgentRuntime)
    assert "self._tell_body_stays()\n            self._arm_idle_review()" in source


def test_real_work_state_keeps_unselected_candidate_distinct_from_current_work():
    runtime, _, trace, _, loop = idle_runtime()
    runtime.work_now = runner_module.AgentRuntime.work_now.__get__(runtime)
    runtime.fact_records.latest_view = {"needs": [{"id": "stone-kit", "state": {"workable": True}}]}
    runtime.reflex_manager.body_busy = lambda: False
    assert runtime.work_now() == fact_view.WAITING
    assert runtime.body_stays_notice() is None
    end_turn(runtime)
    assert len(loop.later) == 1
    runtime.work_records = SimpleNamespace(current=None, suspended=[SimpleNamespace(
        execution=SimpleNamespace(wait={"meanwhile": "free"}))])
    assert runtime.work_now() == fact_view.FREE_WAIT
    runtime.work_records.suspended[0].execution.wait["meanwhile"] = "hold"
    assert runtime.work_now() == fact_view.HELD_WAIT
    assert fact_view.body_work_state({"needs": [], "body_working": True}) == fact_view.WORKING
    assert fact_view.body_work_state({"needs": [{"state": {"running": True}}],
                                      "body_working": False}) == fact_view.WAITING
    fire(loop)
    assert trace[-1][0] == "idle_review_dropped"
    runtime.reflex_manager.body_busy = lambda: True
    assert runtime.work_now() == fact_view.WORKING
    for mode, state in (("hold", fact_view.HELD_WAIT), ("free", fact_view.FREE_WAIT)):
        view = {"program_work": {"wait": {"meanwhile": mode}}, "needs": []}
        assert fact_view.body_work_state(view) == state
        assert fact_view.body_work_state(view, steps_run=True) == fact_view.WORKING
