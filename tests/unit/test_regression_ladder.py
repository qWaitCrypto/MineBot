from tools.ladder.ladder import RUNGS, arena_result, compare


def _report():
    row = {"status": "pass", "deaths": 0, "damage": 1.0, "seconds": 2.0, "cleared": 3}
    return {"commit": "test", "setup": {"provider": "ds", "trials": 3},
            "rungs": {rung.name: dict(row) for rung in RUNGS}}


def test_regression_ladder_flags_regression_and_missing_coverage():
    before, after = _report(), _report()
    after["rungs"]["creeper_open"]["deaths"] += 1
    after["rungs"]["low_health"]["deaths"] += 1
    del after["rungs"]["deep_pool"]
    assert compare(after, before) == ["creeper_open: deaths 0 → 1",
                                     "deep_pool: missing observations or runner error"]


def test_an_arena_timeout_is_distinct_from_death_and_clear():
    rung = RUNGS[0]
    row = {"scenario": rung.case, "damage_taken": 1, "lowest_health": 19, "seconds": 5}
    data = arena_result(rung, [dict(row, outcome="cleared"), dict(row, outcome="timeout")], 2)
    assert data == {"status": "fail", "deaths": 0, "cleared": 1, "damage": 1,
                    "lowest_health": 19, "seconds": 5}


def test_build_success_without_the_requested_scene_is_not_a_pass():
    import pytest
    from tools.ladder.ladder import game_result

    rung = next(r for r in RUNGS if r.name == "deep_pool")
    with pytest.raises(ValueError, match="missing pass evidence"):
        game_result(rung, 0, "MINEBOT_INSTINCT PASS swimDeepPool other test\nBUILD SUCCESSFUL")
    with pytest.raises(ValueError, match="missing pass evidence"):
        game_result(rung, 0, "MINEBOT_SWIM deepPool ticks=40 reason=ashore")
    assert game_result(rung, 0, "MINEBOT_SWIM PASS swimDeepPool longest_tick_ms=40")["status"] == "pass"
    assert game_result(rung, 1, "java.lang.AssertionError: missed the shore")["status"] == "fail"
    with pytest.raises(ValueError, match="Gradle exited"):
        game_result(rung, 1, "java compiler failed")


def test_builder_and_projectile_cases_require_their_own_marker():
    import pytest
    from tools.ladder.ladder import game_result

    for name, family in (("missing_material", "REGION"), ("blocked_clear", "REGION"),
                         ("working_builder", "REGION"), ("fireball_back", "FIGHTUNIT"),
                         ("fireball_bridge", "FIGHTUNIT"), ("ghast_below", "FIGHTUNIT"), ("melee_gap", "FIGHTUNIT")):
        rung = next(r for r in RUNGS if r.name == name)
        assert game_result(rung, 0, f"MINEBOT_{family} PASS {rung.case} detail")["status"] == "pass"
        with pytest.raises(ValueError):
            game_result(rung, 0, f"MINEBOT_{family} PASS other detail")


def test_timeout_stops_the_child_as_well_as_its_wrapper(tmp_path):
    import os
    import subprocess
    import sys

    import pytest
    from tools.ladder.ladder import run_group

    # The child takes a file lock. The parent is just a wrapper.
    import fcntl
    child = "import fcntl,time; f=open('lock','w'); fcntl.flock(f,2); print('started', flush=True); time.sleep(60)"
    wrapper = f"import subprocess,sys; subprocess.run([sys.executable, '-c', {child!r}])"
    log = tmp_path / "trial.log"
    with pytest.raises(subprocess.TimeoutExpired):
        run_group([sys.executable, "-c", wrapper], tmp_path, os.environ, log, 1)
    assert "started" in log.read_text()
    with (tmp_path / "lock").open() as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_hold_requires_the_overhead_mob_and_sealed_walls_for_the_whole_trial():
    rung = next(r for r in RUNGS if r.name == "sealed_hold")
    row = {"scenario": rung.case, "damage_taken": 0, "lowest_health": 20, "seconds": 20}
    assert arena_result(rung, [dict(row, outcome="held")], 1)["status"] == "pass"
    for outcome in ("breach", "cleared", "timeout", "died"):
        assert arena_result(rung, [dict(row, outcome=outcome)], 1)["status"] == "fail"
