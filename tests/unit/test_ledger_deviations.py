"""Compare ledger readings without modifying, persisting or sending anything."""
from minebot.app import ledger


def _need(need_id, *, gap=None, have=None, workable=True, owner="agent", status="active", pace=None, source=None,
          why=None, mark=None):
    state = {"workable": workable, "tries": []}
    if gap is not None:
        state.update(gap=gap, have=have if have is not None else 12 - gap, target=12)
    if source is not None:
        state["source"] = source
    if why is not None:
        state["not_workable_because"] = why
    if mark is not None:
        state["pace_mark"] = mark
    need = {"id": need_id, "order": 0, "owner": owner, "says": need_id, "status": status, "state": state}
    if gap is not None:
        need["measure"] = {"count": "ender_eye", "target": 12}
    if pace is not None:
        need["pace"] = pace
    return need


def _kinds(found):
    return [(item["need_id"], item["kind"]) for item in found]


def test_the_kinds_are_the_four_of_the_contract():
    assert ledger.DEVIATION_KINDS == ("gap_grew", "pace_missed", "nothing_workable", "relevant_fact", "running_low")


def test_a_gap_that_grew_on_an_agent_need_is_a_deviation_and_one_that_closed_is_not():
    before = [_need("eyes", gap=4)]
    grown = ledger.ledger_deviations(before, [_need("eyes", gap=6)], 10.0)
    assert grown == [{"need_id": "eyes", "kind": "gap_grew",
                      "fact": "The gap of “eyes” grew from 4 to 6 (6 ender_eye counted now)."}]
    assert ledger.ledger_deviations(before, [_need("eyes", gap=3)], 10.0) == []
    # The Body's own needs keep the Body busy; their gaps are not the Agent's deviations.
    assert ledger.ledger_deviations([_need("food", gap=1, owner="body")], [_need("food", gap=5, owner="body")], 1) == []
    # No earlier reading of a need: nothing to compare.
    assert ledger.ledger_deviations([], [_need("eyes", gap=6)], 10.0) == []


def test_paused_items_still_show_counts_but_cannot_deviate_or_restart_the_idle_notice():
    pace = {"gap_down_by": 1, "within_s": 10}
    def view(gap, status, sources):
        return [_need("iron", gap=3, workable=False),
                _need("torches", gap=gap, status=status, workable=False, pace=pace,
                      source={"known": sources, "kind": "sight", "what": "torch", "pos": [4, 60, 0]})]

    before = ledger.with_pace_marks(None, view(1, "active", 1), 0)
    paused = view(2, "paused", 2)
    assert ledger.ledger_deviations(before, paused, 12) == []
    kept = ledger.with_pace_marks(before, paused, 12)
    assert kept["needs"][1]["state"]["gap"] == 2
    again = view(3, "paused", 3)
    assert ledger.ledger_deviations(kept, again, 38) == []
    kept = ledger.with_pace_marks(kept, again, 38)
    resumed = view(4, "active", 4)
    assert _kinds(ledger.ledger_deviations(kept, resumed, 63)) == [(None, "nothing_workable")]
    kept = ledger.with_pace_marks(kept, resumed, 63)
    assert ledger.ledger_deviations(kept, resumed, 72) == []
    assert _kinds(ledger.ledger_deviations(kept, resumed, 73)) == [("torches", "pace_missed")]


def test_a_missed_pace_is_said_once_and_the_count_starts_again():
    pace = {"gap_down_by": 2, "within_s": 600}
    first = {"at": 0.0, "needs": [_need("eyes", gap=9, pace=pace)]}
    kept = ledger.with_pace_marks(None, first, 0.0)
    assert kept["needs"][0]["state"]["pace_mark"] == {"gap": 9, "at": 0.0}
    # One closer in 300 s: within the pace's time, nothing.
    later = {"needs": [_need("eyes", gap=8, pace=pace)]}
    assert ledger.ledger_deviations(kept, later, 300.0) == []
    kept = ledger.with_pace_marks(kept, later, 300.0)
    assert kept["needs"][0]["state"]["pace_mark"] == {"gap": 9, "at": 0.0}
    # 600 s since the mark, the gap closed by 1 of 2: missed, said once.
    late = {"needs": [_need("eyes", gap=8, pace=pace)]}
    found = ledger.ledger_deviations(kept, late, 600.0)
    assert _kinds(found) == [("eyes", "pace_missed")]
    assert found[0]["fact"] == ("The gap of “eyes” went from 9 to 8 in 600 s; the pace written for it is 2 closer "
                                "within 600 s.")
    kept = ledger.with_pace_marks(kept, late, 600.0)
    assert kept["needs"][0]["state"]["pace_mark"] == {"gap": 8, "at": 600.0}
    assert ledger.ledger_deviations(kept, late, 700.0) == []
    # Closing it by the pace sets a new mark: no miss.
    met = {"needs": [_need("eyes", gap=6, pace=pace)]}
    assert ledger.ledger_deviations(kept, met, 1200.0) == []
    assert ledger.with_pace_marks(kept, met, 1200.0)["needs"][0]["state"]["pace_mark"] == {"gap": 6, "at": 1200.0}


def test_nothing_workable_is_said_when_the_last_workable_need_goes():
    before = [_need("eyes", gap=4), _need("food", owner="body")]
    after = [_need("eyes", gap=4, workable=False, why="It runs now."),
             _need("food", owner="body", workable=False, why="It is marked paused.", status="paused")]
    found = ledger.ledger_deviations(before, after, 5.0)
    assert found == [{"need_id": None, "kind": "nothing_workable",
                      "fact": "No need on the ledger can be worked on now (eyes 8/12: It runs now)."}]
    # Said once: the next reading with nothing workable either is no new deviation.
    assert ledger.ledger_deviations(after, after, 6.0) == []
    # The first reading says it too.
    assert _kinds(ledger.ledger_deviations(None, after, 0.0)) == [(None, "nothing_workable")]
    # No active need at all: no ledger to work on, nothing said.
    assert ledger.ledger_deviations(None, [_need("x", status="paused", workable=False)], 0.0) == []


def test_a_newly_remembered_source_of_what_a_need_counts_is_a_relevant_fact():
    one = {"kind": "sight", "what": "iron_ore", "count": 1, "pos": [5, 60, 0], "distance": 6, "known": 1}
    two = {**one, "pos": [2, 60, 0], "distance": 3, "known": 2}
    before = [_need("iron", gap=10, source=one)]
    found = ledger.ledger_deviations(before, [_need("iron", gap=10, source=two)], 1.0)
    assert found == [{"need_id": "iron", "kind": "relevant_fact",
                      "fact": "For “iron”, the remembered world now knows 2 source(s) of ender_eye. "
                              "Nearest known source: sight@[2, 60, 0], 3 blocks away."}]
    # The first source known at all is one too; the same count again is not.
    assert _kinds(ledger.ledger_deviations([_need("iron", gap=10)], before, 1.0)) == [("iron", "relevant_fact")]
    assert ledger.ledger_deviations(before, before, 2.0) == []


def test_it_is_pure():
    before = [_need("eyes", gap=4)]
    after = [_need("eyes", gap=6)]
    copies = repr(before), repr(after)
    ledger.ledger_deviations(before, after, 1.0)
    assert (repr(before), repr(after)) == copies


def _running(need_id, **kw):
    need = _need(need_id, workable=False, why="It runs now.", **kw)
    need["state"]["running"] = True
    return need


def test_a_need_that_runs_keeps_the_body_working_so_nothing_workable_waits_for_its_end():
    running = _running("eyes")
    ended = _need("eyes", workable=False, why="Its last run completed.")
    assert _kinds(ledger.ledger_deviations([_need("eyes")], [running], 1.0)) == [(None, "running_low")]
    assert _kinds(ledger.ledger_deviations([running], [ended], 2.0)) == [(None, "nothing_workable")]


def test_running_low_is_said_while_the_body_still_works_on_the_last_workable_need():
    bed = _need("bed", workable=False, why="Its last run stalled, and nothing its conditions read has changed since.")
    found = ledger.ledger_deviations([_need("iron"), bed], [_running("iron"), bed], 1.0)
    assert found == [{"need_id": None, "kind": "running_low",
                      "fact": "Work left for the Body: “iron” runs now, and nothing is ready to start after it. A "
                              "program with when gives Decision a candidate. Not workable now: bed: Its last run stalled, and nothing its "
                              "conditions read has changed since."}]
    # Another need waits behind the one that runs: the queue is not low.
    assert ledger.ledger_deviations([_need("iron")], [_running("iron"), _need("food")], 1.0) == []


def test_running_low_counts_the_paces_the_agent_wrote_against_the_mark():
    pace = {"gap_down_by": 1, "within_s": 30}
    # A run with nothing behind it is said as it starts, however long its pace says it lasts; not again near its end.
    long_run = {"at": 0.0, "needs": [_running("eyes", gap=6, pace=pace)]}  # 180 s left by its pace
    assert _kinds(ledger.ledger_deviations([_need("eyes", gap=6, pace=pace)], long_run, 0.0)) == [(None, "running_low")]
    kept = ledger.with_pace_marks(None, long_run, 0.0)
    assert ledger.ledger_deviations(kept, {"at": 120.0, "needs": [_running("eyes", gap=2, pace=pace)]}, 120.0) == []
    # With work waiting behind the run, the paces say when it runs low.
    behind = [_running("eyes", gap=6, pace=pace), _need("wood", gap=2, pace=pace)]  # 240 s left
    assert ledger.ledger_deviations(None, {"at": 0.0, "needs": behind}, 0.0) == []
    kept = ledger.with_pace_marks(None, {"at": 0.0, "needs": behind}, 0.0)
    near_end = {"at": 120.0, "needs": [_running("eyes", gap=1, pace=pace), _need("wood", gap=1, pace=pace)]}
    found = ledger.ledger_deviations(kept, near_end, 120.0)
    assert found == [{"need_id": None, "kind": "running_low",
                      "fact": "Estimated work including candidates (“eyes”, “wood”) at the stated rates is 60 s."}]
    # The same pace on unchosen candidates is not a running queue.
    short = [_need("a", gap=1, pace=pace), _need("b", gap=1, pace=pace)]
    assert ledger.ledger_deviations([], short, 0.0) == []


def test_running_low_is_said_once_for_the_same_work_and_again_after_a_refill():
    food_off = _need("food", workable=False, why="Its condition was checked and does not hold now.")
    low = {"at": 1.0, "needs": [_running("iron"), food_off]}
    kept = ledger.with_pace_marks([_need("iron"), food_off], low, 1.0)
    assert kept[ledger.LOW_SAID] == ["iron"]
    # A condition that flickers puts food in hand and out again: not said again for the same work.
    flicker = {"at": 2.0, "needs": [_running("iron"), _need("food")]}
    assert ledger.ledger_deviations(kept, flicker, 2.0) == []
    kept = ledger.with_pace_marks(kept, flicker, 2.0)
    assert ledger.ledger_deviations(kept, low, 3.0) == []
    # The Agent wrote new work and it is the last that runs: said for it.
    refill = {"at": 4.0, "needs": [_need("iron", workable=False, why="Its last run completed."), food_off,
                                   _running("wood")]}
    assert _kinds(ledger.ledger_deviations(kept, refill, 4.0)) == [(None, "running_low")]
    # With no work left the record is cleared: the same need running again later is said again.
    dry = {"at": 5.0, "needs": [_need("iron", workable=False, why="Its last run completed."), food_off]}
    kept = ledger.with_pace_marks(kept, dry, 5.0)
    assert kept[ledger.LOW_SAID] is None
    assert _kinds(ledger.ledger_deviations(kept, low, 6.0)) == [(None, "running_low")]
