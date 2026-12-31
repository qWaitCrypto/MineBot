"""A protective action Decision stopped early is not said as one that did not help."""

from minebot.app import reflex_question as rq


def _drowning(window, stopped):
    now, health, before = 100.0, 20.0, {}
    for _ in range(5):
        window.note_protection(now, "surface")
        for _ in range(3):
            now += 1.0
            health -= 1.0
            before = window.add(now, {"health": health, "oxygen": 0.0})
        if stopped:
            window.note_protection_stopped("surface")
        else:
            window.note_protection_result("surface", False)
    return before


def test_attempts_that_ended_by_themselves_are_said():
    assert _drowning(rq.VitalWindow(), stopped=False).get("protection_repeat", {}).get("choice") == "surface"


def test_attempts_stopped_by_decision_are_not_said_as_not_helping():
    assert "protection_repeat" not in _drowning(rq.VitalWindow(), stopped=True)
