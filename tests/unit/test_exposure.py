"""Who can hurt the Body: the one Python reader of the exposure facts and the scope (minebot/app/exposure.py)."""
from types import SimpleNamespace

INF = float("inf")  # no posture: only a source that was not there asks

from minebot.contract import exposure


from tests.unit._exposure_facts import cell, creeper, facts as view, source


def test_here_reads_the_cell_with_its_sources_in_time_order():
    read = exposure.here(view(cell([source(earliest=6.49), creeper()])))
    assert read is not None and not read.clear
    assert [(s.name, s.way, s.earliest_s) for s in read.reaching()] == [("Creeper", "blast", 1.2), ("Zombie", "melee", 6.49)]
    assert read.health_in_horizon == 17.0 and read.horizon_s == 10.0


def test_a_reading_older_than_the_limit_or_without_an_age_is_unknown_not_clear():
    fact = cell([])
    assert exposure.here(view(fact, age=exposure.STALE_TICKS)) is not None
    assert exposure.here(view(fact, age=exposure.STALE_TICKS + 1)) is None
    assert exposure.here({"exposure_here": fact}) is None
    assert exposure.here({"exposure_here": fact, "exposure_cost": {"age_ticks": 1, "error": "boom"}}) is None
    assert exposure.here({}) is None and exposure.here(view(None)) is None
    assert exposure.here(view(cell([]))).clear


def test_a_source_that_cannot_act_is_no_source_of_harm():
    unseen = creeper(None, 0.0, "creeper-2", why="no_sight")
    read = exposure.sealed_here(view(here=None, sealed=cell([unseen])))
    assert read is not None and read.clear and read.sources[0].why == "no_sight" and not read.sources[0].acts


def test_a_source_beyond_the_horizon_does_not_count():
    read = exposure.here(view(cell([source(earliest=12.0)], horizon=10.0)))
    assert read is not None and read.clear


def test_a_malformed_fact_is_unknown():
    assert exposure.here(view({"sources": "no"})) is None
    assert exposure.here(view({"sources": [{"way": "teleport", "health": 1}]})) is None


class Body:
    def __init__(self, data, ok=True):
        self.data, self.ok, self.asked = data, ok, []

    def perceive(self, scope, params):
        self.asked.append((scope, params))
        return SimpleNamespace(ok=self.ok, data=self.data)


def test_a_fall_beside_the_body_is_read_with_the_creatures_not_lost_with_them():
    # The Body says a drop beside it as a source of its own; unread, the whole cell was unknown, the creatures in it
    # with it, and Decision was asked again whenever a hostile turned its head.
    drop = source("drop@1,64,0", "fall", "drop", None, 20.0, "step", from_cell=[1, 64, 0], why="one step",
                  may_fall=True, fall_cell=[1, 64, 0])
    here = exposure.here(view(here=cell([source(earliest=5.0, via="unwalked"), drop])))
    assert here is not None
    assert [(item.way, item.acts) for item in here.sources] == [("melee", True), ("drop", False)]
    assert [item.way for item in here.reaching()] == ["melee"]


def test_query_asks_the_scope_and_parses_each_cell_in_order():
    body = Body({"cells": [cell([source()], at=(1, 64, 1)), cell([], at=(2, 64, 2))]})
    read = exposure.query(body, [(1, 64, 1), (2, 64, 2)], horizon_s=5, sealed=True)
    assert body.asked == [("exposure", {"cells": [[1, 64, 1], [2, 64, 2]], "sealed": True, "horizon_s": 5.0})]
    assert [c.cell for c in read] == [(1, 64, 1), (2, 64, 2)] and read[1].clear and not read[0].clear


def test_query_with_no_answer_is_none():
    assert exposure.query(Body({}, ok=False), [(0, 64, 0)]) is None
    assert exposure.query(Body({"cells": ["x"]}), [(0, 64, 0)]) is None
    assert exposure.query(object(), [(0, 64, 0)]) is None


def test_query_splits_more_cells_than_the_scope_takes():
    body = Body({"cells": []})
    exposure.query(body, [(i, 64, 0) for i in range(exposure.MOST_CELLS + 1)])
    assert [len(params["cells"]) for _scope, params in body.asked] == [exposure.MOST_CELLS, 1]


def watch_of(sources, mobs, at=0.0):
    return exposure.watch(view(cell(sources)) if sources is not None else {}, mobs, at)


def test_asked_again_when_a_source_appears_within_the_horizon():
    asked = watch_of([], {"zombie-1": frozenset()})
    assert exposure.changed(asked, watch_of([source()], {"zombie-1": frozenset()}), sooner_s=INF)
    assert not exposure.changed(asked, watch_of([], {"zombie-1": frozenset()}), sooner_s=INF)


def test_asked_again_when_a_source_gets_a_second_sooner_but_not_less():
    asked = watch_of([source(earliest=5.0)], {})
    assert not exposure.changed(asked, watch_of([source(earliest=4.2)], {}), sooner_s=1.0)
    assert exposure.changed(asked, watch_of([source(earliest=4.0)], {}), sooner_s=1.0)
    assert not exposure.changed(asked, watch_of([source(earliest=8.0)], {}), sooner_s=1.0)


def test_with_no_posture_only_a_new_source_asks_again():
    asked = watch_of([source(earliest=5.0)], {})
    assert not exposure.changed(asked, watch_of([source(earliest=0.5)], {}), sooner_s=INF)
    assert exposure.changed(asked, watch_of([source(earliest=5.0), source("z-2", earliest=9.0)], {}), sooner_s=INF)


def test_a_source_walking_in_as_it_was_able_to_is_no_news():
    asked = watch_of([source(earliest=6.0)], {}, at=100.0)
    assert not exposure.changed(asked, watch_of([source(earliest=3.2)], {}, at=102.0), sooner_s=1.0)
    assert not exposure.changed(asked, watch_of([source(earliest=4.5)], {}, at=101.0), sooner_s=1.0)
    assert exposure.changed(asked, watch_of([source(earliest=2.0)], {}, at=102.0), sooner_s=1.0)


def test_a_hostile_in_view_with_no_source_asks_nothing_while_exposure_is_known():
    asked = watch_of([], {})
    assert not exposure.changed(asked, watch_of([], {"zombie-9": frozenset({"aggressive"})}), sooner_s=INF)


def test_with_no_exposure_a_new_hostile_or_a_new_sign_asks_again_at_any_distance():
    asked = watch_of(None, {"zombie-1": frozenset()})
    assert not exposure.changed(asked, watch_of(None, {"zombie-1": frozenset()}), sooner_s=INF)
    assert exposure.changed(asked, watch_of(None, {"zombie-1": frozenset(), "skeleton-2": frozenset()}), sooner_s=INF)
    assert exposure.changed(asked, watch_of(None, {"zombie-1": frozenset({"approaching"})}), sooner_s=INF)
    assert exposure.changed(exposure.NOTHING_SEEN, watch_of(None, {"zombie-1": frozenset()}), sooner_s=INF)


def test_a_walled_in_cell_may_say_how_many_blocks_the_walls_take():
    read = exposure.parse_cell({**cell([]), "blocks_needed": 7})
    assert read.blocks_needed == 7 and exposure.parse_cell(cell([])).blocks_needed is None
