"""Lifecycle, recovery, ownership and acceptance are independent."""
from threading import RLock
from types import SimpleNamespace

from minebot.app import ledger
from minebot.app.ladder_view import ladder_section
from minebot.app.reflex_tools import ReflexActivity, ReflexManager


def test_log_cannot_resurrect_a_suspended_attempt_or_lend_its_offer_to_a_rewrite():
    task = ReflexActivity("old", {}, project_id="bow", record_id="r", status="suspended", method_revision=3)
    manager = SimpleNamespace(_activities={"old": task}, _lock=RLock())
    def live():
        return ReflexManager.project_activity(manager)["bow"]

    def show(activity, revision):
        item = {"id": "bow", "intent": "prepare", "program": {"code": "report('x')"}}
        stale = {"id": "bow", "says": "prepare", "state": {
            "attempt": "running", "method_revision": 3, "running": True, "workable": False,
            "not_workable_because": "It runs now."}}
        return ladder_section({"profile": {"projects": [item]}}, lambda _: {"state": "running"},
                              board=[{"item": "bow", "state": "running"}], needs=[stale],
                              activity=activity, marks_of=lambda _: {"method_revision": revision})

    assert ledger.attempt_state("running", live(), 3) == ("suspended", None)
    text = show({"bow": live()}, 3)
    assert "Suspended" in text and "runs now" not in text and "bow: running" not in text
    task.resume_after = {"record": "r"}
    frozen = live()
    assert ledger.attempt_state("running", frozen, 3) == ("suspended", {"record": "r"})
    assert ledger.attempt_state("running", frozen, 4) == ("unsettled", None)
    assert "unsettled" in show({"bow": frozen}, 4)
    assert "unconfirmed" in show({}, 3)
    task.cancel_reason = "method_rewritten"
    assert not live()["resume_after"] and frozen["resume_after"]
    task.status = "stopping"
    assert ledger.attempt_state("running", live(), 3) == ("stopping", None)
    assert ledger.attempt_state("completed", None, 4) == ("completed", None)
