from datetime import UTC

import pytest

from tools.levers.survival import measure, server_deaths


def frame(t, *, count=1, hp=10, **overrides):
    mob = {"hostile": True, "in_sight": True, "dist2": 64, **overrides}
    facts = {"health": hp, "entities": [mob] * count}
    return {"ts": t, "event": "call_supervision_request", "frame_input": {"execution": {"facts": facts}}}


def low(t, hp):
    return {"ts": t, "event": "body_progress", "health": hp}


def test_episode_boundaries_death_splits_and_missing_denominator():
    rows = [frame(1), low(2, 6), frame(16), low(17, 1), {"ts": 18, "event": "reflex_death"},
            {"ts": 18.5, "event": "reflex_respawned"},
            low(19, 2), frame(20), frame(28, in_sight=False), frame(34, dist2=64.1), low(37, 0),
            frame(40), {"ts": 55, "event": "reflex_death"}]
    result = measure(rows)
    assert result["visible_death_15s"] == {"count": 2, "episodes": 3, "rate": 2/3}
    assert result["low_health_survival"] == {"count": 1, "episodes": 2, "rate": .5}
    assert measure([low(1, 0)])["low_health_survival"]["rate"] is None


def test_server_clock_splits_samples_before_delayed_trace_death(tmp_path):
    log = tmp_path / "server.log"
    log.write_text("[00:00:01] [Server thread/INFO]: Bot drowned\n")
    rows = [low(86399, 3), {"ts": 86402.1, "event": "reflex_respawned"}, low(86402.2, 3),
            {"event": "reflex_death", "ts": 86405}, low(86418, 20)]
    deaths = server_deaths(log, "Bot", 86399, UTC)
    assert deaths == [86401]
    result = measure(rows, deaths=deaths)
    assert result["unmatched_deaths"] == 1
    assert result["low_health_survival"] == {"count": 1, "episodes": 2, "rate": .5}


@pytest.mark.parametrize("second, rows", [
    pytest.param(48, [low(47.736, .275), low(48.860, .275),
                      {"ts": 49.041, "event": "reflex_state_changed", "to": "dead"},
                      {"ts": 49.722, "event": "body_event", "name": "death"}, low(50.006, 20)],
                 id="dead-then-body-event"),
    pytest.param(45, [low(45.453, 1.225), low(45.753, 1.225), low(45.958, 1.225),
                      {"ts": 46.175, "event": "reflex_state_changed", "to": "dead"}],
                 id="state-change"),
    pytest.param(51, [low(51.334, .78), low(51.628, .78), low(51.827, .78),
                      {"ts": 52.068, "event": "tool_raw_result", "raw_result": {"reason": "death"}}],
                 id="raw-tool-result"),
])
def test_live_tail_before_local_death_is_not_a_survivor(second, rows):
    result = measure(rows, deaths=[second])
    assert result["low_health_survival"] == {"count": 0, "episodes": 1, "rate": 0}
    assert result["low_health_death_15s"] == {"count": 1, "episodes": 1, "rate": 1}
    assert result["unmatched_deaths"] == 0


@pytest.mark.parametrize("tail, dead", [(44.789, 44.896), (51.509, 51.607)])
def test_multi_enemy_tail_uses_same_life_boundary(tail, dead):
    rows = [frame(tail - 2, count=2), frame(tail, count=2),
            {"ts": dead, "event": "reflex_state_changed", "to": "dead"}, frame(dead + .1, count=2),
            {"ts": dead + .2, "event": "body_event", "name": "respawned"},
            frame(dead + 1, count=2, hp=0), low(dead + 20, 20)]
    result = measure(rows, deaths=[int(dead)])
    assert result["visible_death_15s"] == result["multi_enemy_death_15s"] == {"count": 1, "episodes": 1, "rate": 1}


def test_respawn_precedes_delayed_death_notification():
    rows = [low(19.141, .875), {"ts": 19.442, "event": "tool_raw_result", "raw_result": {"reason": "death"}},
            low(19.6, 1), low(19.889, 20), low(20, 2),
            {"ts": 28.494, "event": "reflex_state_changed", "to": "dead"},
            {"ts": 28.513, "event": "reflex_death"}, low(36, 20)]
    result = measure(rows, deaths=[19])
    assert result["low_health_survival"] == {"count": 1, "episodes": 2, "rate": .5}


def test_first_marker_closes_life_until_respawn_and_late_samples_keep_their_time():
    rows = [low(1, 20), low(10.1, 0), low(10.2, 2), {"ts": 10.6, "event": "body_event", "name": "death"},
            {"ts": 11, "event": "body_event", "name": "respawned"}, low(11.1, 4),
            {**low(12, 1), "sampled_at_ms": 10050}, low(27, 20)]
    result = measure(rows, deaths=[10])
    assert result["low_health_survival"] == {"count": 1, "episodes": 2, "rate": .5}
    assert result["low_health_death_15s"]["count"] == 1


def test_dead_interval_cannot_open_low_episode_even_before_later_marker():
    rows = [low(1, 20), low(10.1, 0), low(10.2, 2), {"ts": 10.6, "event": "body_event", "name": "death"},
            low(11, 3), {"ts": 12, "event": "reflex_respawned"}, low(30, 20)]
    assert measure(rows, deaths=[10])["low_health_survival"]["episodes"] == 0


def test_first_hit_window_does_not_slide_with_long_episode():
    rows = [low(1, 6), low(16, 2), {"ts": 16.01, "event": "body_event", "name": "death"}]
    result = measure(rows, deaths=[16])
    assert result["unmatched_deaths"] == 0
    assert result["low_health_death_15s"] == {"count": 0, "episodes": 1, "rate": 0}
    assert result["low_health_survival"] == {"count": 0, "episodes": 1, "rate": 0}


def test_cutoff_censors_only_incomplete_windows():
    rows = [low(0, 20), low(40, 5), low(54, 2), low(61, 0)]
    result = measure(rows, minutes=1, deaths=[61])
    assert result["low_health_survival"] == {"count": 0, "episodes": 0, "rate": None, "censored": 1}
    assert result["low_health_death_15s"] == {"count": 0, "episodes": 1, "rate": 0}


def test_encounter_denominators_keep_observed_tail_as_in_report_n3():
    result = measure([frame(0), frame(55, count=2), low(61, 0)], minutes=1, deaths=[61])
    assert result["visible_death_15s"] == {"count": 0, "episodes": 2, "rate": 0, "incomplete": 1}
    assert result["multi_enemy_death_15s"] == {"count": 0, "episodes": 1, "rate": 0, "incomplete": 1}
