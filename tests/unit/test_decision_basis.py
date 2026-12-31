import copy
import time

from minebot.app import act_frame
from minebot.app.body_loop import _idle_basis
from minebot.contract.sleep import SLEEP_START_TICK


def test_wait_recheck_depends_on_facts_not_on_time_or_language():
    work = {"wait": {"condition": "facts.time >= 12572", "meanwhile": "hold",
                     "deadline": time.monotonic() + 180},
            "attempt": {"id": "r", "purpose": "get food"},
            "stage": {"steps": ["equip ok", "walk ok"], "reports": [["ate", False]]}}
    facts = {"program_work": work, "health": 20, "food": 6, "time": 7510, "dimension": "overworld",
             "agent_call_since": {"age_s": 1, "health_lost": 0}}
    request = {"state": {"work": act_frame.waiting_words(facts)},
               "questions": {"act": {"criteria": {"call_agent": "tell", "continue": "hold"}}}}
    assert "ate" in request["state"]["work"] and "get food" in request["state"]["work"]
    frame = act_frame.Frame(request)
    original = _idle_basis(facts, frame)
    request["state"]["work"] = "措辞完全不同"
    request["questions"]["act"]["criteria"] = {"continue": "等", "call_agent": "通知"}
    assert _idle_basis({**facts, "time": 7511, "agent_call_since": {"age_s": 12, "health_lost": 0}}, frame) == original
    for delta in ({"health": 18}, {"food": 7}, {"time": SLEEP_START_TICK}, {"time": SLEEP_START_TICK-10},
                  {"on_fire": True}, {"agent_thinking": True}, {"dimension": "the_end"},
                  {"inventory_usable": {"cooked_beef": 1}}, {"entities": []}):
        assert _idle_basis({**facts, **delta}, frame) != original
    for field, delta in [("attempt", {"id": "new"}), ("wait", {"meanwhile": "free"}),
                         ("stage", {"reports": [["ate", True]]}), ("wait", {"condition": "False"})]:
        changed = copy.deepcopy(facts)
        changed["program_work"][field].update(delta)
        assert _idle_basis(changed, frame) != original
    request["questions"]["act"]["criteria"]["defend"] = "block"
    assert _idle_basis(facts, frame) != original


def test_cleared_instinct_age_is_not_an_event_but_a_new_outcome_is():
    old = {"kind": "cushion", "outcome": "cleared", "ago_ticks": 25853}
    frame = act_frame.Frame({"questions": {}})
    def basis(event):
        return _idle_basis({"instinct": {"last": event}}, frame)
    assert basis(old) == basis(dict(old, ago_ticks=29903))
    assert basis(old) != basis(dict(old, outcome="failed"))
    assert basis(old) != basis(dict(old, kind="swim"))
    assert old["ago_ticks"] == 25853


def test_animals_do_not_reopen_a_wait_with_only_stay_available():
    frame = act_frame.Frame({"questions": {"q": {"criteria": {"stay": "Stay"}}}})
    f = {"position": [0, 64, 0], "entities": [], "program_work": {"wait": {"condition": "daylight"}}}
    sheep = {"type": "sheep", "health": 8, "pos": [3, 64, 2]}
    seen = dict(f, entities=[sheep])
    assert _idle_basis(f, frame) == _idle_basis(seen, frame)
    frame.request["questions"] = {"act": {"criteria": {"call_agent": "wake", "continue": "wait"}}}
    assert _idle_basis(f, frame) == _idle_basis(seen, frame)
    frame.request["questions"]["q"] = {"criteria": {"need_food": "hunt"}}
    assert _idle_basis(f, frame) != _idle_basis(seen, frame)


def test_elapsed_history_in_choices_does_not_mask_live_times():
    from minebot.app.reflex_question import without_ages
    assert without_ages("hurt 1.5 s ago") == without_ages("hurt 12s ago")
    assert without_ages("impact in 1.5 s") != without_ages("impact in 12s")
    assert without_ages("lost 2 HP 1s ago") != without_ages("lost 5 HP 1s ago")


def test_only_work_with_inventory_evidence_reconsiders_material_changes():
    from minebot.app import reflex_question as rq

    def basis(key, stock, *, shown=True):
        request = {"state": {"inventory": rq.inventory_words(stock)} if shown else {},
                   "questions": {"act": {"criteria": {"continue": "wait", key: "choose"}}}}
        return _idle_basis({"inventory": stock}, act_frame.Frame(request))

    for key in ("need_line", "rule_job_line_1", "review_line"):
        assert basis(key, {}) != basis(key, {"redstone": 4})
        assert basis(key, {"redstone": 4, "quartz": 2}) == basis(key, {"quartz": 2, "redstone": 4})
        assert basis(key, {}, shown=False) == basis(key, {"redstone": 4}, shown=False)
    for key in ("melee", "move_away", "stay", "call_agent"):
        assert basis(key, {}) == basis(key, {"redstone": 4})
