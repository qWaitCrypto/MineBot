"""After a protective action: whether danger stopped the same work again at
the same place, which the next frame says as a fact."""
import asyncio
from types import SimpleNamespace

from minebot.app.body_loop import BodyLoop


def interruption(pos, choice="move_away", inventory=None):
    """One stop of the work by a default action, as _run_default_action records it."""
    facts = {"reason": "decision_default_tool", "decision": {"choice": choice},
             "default_action": {"choice": choice, "tool": choice}}
    return {"result": {"metrics": {"direct_call_handoff": {"facts": facts}}},
            "body": {"position": pos, "inventory": {"leaf_litter": 1} if inventory is None else inventory}}


class Answer:
    def __init__(self, choice):
        self.choice, self.asked = choice, []

    async def ask(self, payload, **kwargs):
        self.asked.append(payload)
        raw = None if self.choice is None else {"answers": {"r": {"choice": self.choice}}}
        return SimpleNamespace(raw=raw)


def loop_with(answer):
    events = []
    runtime = SimpleNamespace(decision_client=answer, trace=SimpleNamespace(emit=lambda event, **data: events.append((event, data))))
    loop = BodyLoop(runtime)
    loop._client = answer
    return loop, events


def record(history, **context):
    return {"call_id": "work", "tool": "collect_resource", "params": {"item": "logs", "count": 8},
            "history": history, "supervision_context": {"intent": "at least 8 oak_log in the inventory", **context}}


def test_first_interruption_is_not_asked_and_keeps_the_ordinary_question():
    answer = Answer("same")
    loop, _ = loop_with(answer)
    assert not asyncio.run(loop._stopped_again_at_the_same_place(record([interruption([1, 64, 1])])))
    assert answer.asked == []


def test_two_stops_compare_only_the_two_recorded_places():
    answer = Answer("same")
    loop, events = loop_with(answer)
    failed_attempt = {"result": {"success": False, "reason": "no_path"}, "body": {"position": [90, 64, 90]}}
    history = [interruption([151.5, 75.6, 164.1]), failed_attempt, interruption([151.5, 74.7, 164.1])]
    assert asyncio.run(loop._stopped_again_at_the_same_place(record(history)))
    state = answer.asked[0]["state"]
    assert "[151.5, 75.6, 164.1]" in state["last_return"] and "[151.5, 74.7, 164.1]" in state["this_interruption"]
    assert list(answer.asked[0]["questions"]) == ["r"]
    assert [e for e, d in events if d.get("purpose") == "return_place_frame"] == [
        "call_supervision_request", "call_supervision_result"]


def test_different_place_or_no_valid_answer_keeps_the_ordinary_question():
    for choice in ("different", "maybe", None):
        loop, _ = loop_with(Answer(choice))
        history = [interruption([1, 64, 1]), interruption([1, 64, 2])]
        assert not asyncio.run(loop._stopped_again_at_the_same_place(record(history)))


def test_same_place_is_asked_only_after_work_protection_not_idle_protection():
    # Whether it was the same place is a fact for the next frame
    # (test_open_endings_notices); idle protection has no work to go back to.
    history = [interruption([1, 64, 1]), interruption([1, 64, 1])]
    for context, asked in (({}, 1), ({"idle_protection": True}, 0)):
        answer = Answer("same")
        loop, _ = loop_with(answer)
        loop.runtime.registry = None
        asyncio.run(loop._after_default_action(
            record(history, **context), ("go_to_surface", {}), {"success": True}, "id", episode=True))
        assert len(answer.asked) == asked, context


def test_a_repeated_danger_stop_asks_the_same_question_as_before():
    answer = Answer("same")
    loop, _ = loop_with(answer)
    history = [interruption([151.5, 75.6, 164.1]), interruption([151.5, 74.7, 164.1], choice="engage")]
    assert asyncio.run(loop._stopped_again_at_the_same_place(record(history)))
    assert answer.asked[0] == {"state": {
        "agent_intent": "The earlier work was for: “at least 8 oak_log in the inventory”.",
        "last_return": "Before the Body last went back to collect_resource(item=\"logs\", count=8), "
                       "danger stopped it at [151.5, 75.6, 164.1].",
        "this_interruption": "Now danger has stopped it again at [151.5, 74.7, 164.1].",
    }, "questions": {"r": {"type": "choice", "instructions": (
        "Compare the two places. Did danger stop the work again at about the same place?"
    ), "criteria": {
        "same": "Yes: about the same place as before the last return.",
        "different": "No: somewhere else.",
    }}}}


def test_eating_or_scooping_water_is_no_danger_either():
    for choice in ("eat", "scoop_water", "use_bed_1_64_1"):
        answer = Answer("same")
        loop, _ = loop_with(answer)
        history = [interruption([1, 64, 1], choice=choice), interruption([1, 64, 1], choice=choice)]
        assert not asyncio.run(loop._stopped_again_at_the_same_place(record(history)))
        assert answer.asked == []


def test_a_default_between_two_danger_stops_means_the_body_did_not_last_go_back_from_the_first():
    answer = Answer("same")
    loop, _ = loop_with(answer)
    history = [interruption([1, 64, 1]), interruption([1, 64, 1], choice="eat"), interruption([1, 64, 1])]
    assert not asyncio.run(loop._stopped_again_at_the_same_place(record(history)))
    assert answer.asked == []


def test_a_protective_switch_during_a_default_counts_as_danger():
    # Eating was chosen, then a zombie came and move_away replaced it.
    switched = interruption([1, 64, 1], choice="eat")
    switched["result"]["metrics"]["direct_call_handoff"]["facts"]["default_action"]["choice"] = "move_away"
    answer = Answer("same")
    loop, _ = loop_with(answer)
    assert asyncio.run(loop._stopped_again_at_the_same_place(record([interruption([1, 64, 1]), switched])))
    assert len(answer.asked) == 1


def test_items_gained_between_two_danger_stops_are_work_done_and_not_asked():
    answer = Answer("same")
    loop, _ = loop_with(answer)
    history = [interruption([1, 64, 1], inventory={"oak_log": 2, "arrow": 9}),
               interruption([1, 64, 1], inventory={"oak_log": 5, "arrow": 9})]
    assert not asyncio.run(loop._stopped_again_at_the_same_place(record(history)))
    assert answer.asked == []
    # Items spent between them (arrows shot) are no work done: still asked.
    history = [interruption([1, 64, 1], inventory={"oak_log": 2, "arrow": 9}),
               interruption([1, 64, 1], inventory={"oak_log": 2, "arrow": 4})]
    assert asyncio.run(loop._stopped_again_at_the_same_place(record(history)))
    assert len(answer.asked) == 1
