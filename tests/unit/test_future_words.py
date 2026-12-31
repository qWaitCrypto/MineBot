"""Frame wording says no forecast of another creature's act (tools/levers/future_words.py)."""
from tools.levers import future_words


def test_no_frame_module_says_what_a_creature_can_do_or_how_soon():
    assert future_words.scan() == []


def test_a_forecast_comes_back_and_is_found():
    source = '''
def words(source):
    """A docstring may say a zombie can strike within 3 s."""
    return f"the {source.name} can shoot it at the earliest in about {source.earliest_s} s"


def path(horizon):
    return f"nothing can reach it within {horizon} s"
'''
    found = future_words.forecasts(source)
    assert [line for _, line, _ in found] == [4, 8]


def test_the_bodys_own_actions_are_not_forecasts():
    source = '''
RUN = "run from the mobs until it is far enough away, or no better place to stand is near."
SWITCH = f"leaves the Body without an action for about {1.2:.1f} s."
NEAR = f"no level ground to step onto within {3} blocks"
'''
    assert future_words.forecasts(source) == []
