from minebot.app import reflex_question as rq


def test_protection_state_says_the_time_of_day_after_the_body_line():
    state = {"agent_rules": "rules", "body": "Health is 20 of 20.", "threats": "Zombie, 3 blocks away.",
             "inventory": "cobblestone 5", "task": "not a protection fact"}
    out = rq.protection_state(state, {"time": 15000}, ("agent_stance", "agent_rules"))
    assert list(out) == ["agent_rules", "body", "daylight", "threats", "inventory"]
    assert out["daylight"] == "It is night."


def test_protection_state_without_a_clock_adds_nothing():
    out = rq.protection_state({"body": "b", "threats": "t"}, {}, ("agent_rules",))
    assert list(out) == ["body", "threats"]


def test_running_seal_names_the_rule_it_carries_out():
    assert rq.running_seal("shelter_in_place", {"action": "seal"}, "rule_1") == (
        "The Body is sealing itself in where it stands, as the Agent's rule 1 said; the walls are not finished yet.")
    assert rq.running_seal("shelter_in_place", {}, "seal").startswith("The Body is sealing itself in where it stands;")


def test_running_seal_says_nothing_for_other_actions():
    assert rq.running_seal("shelter_in_place", {"action": "look_out"}, "rule_1") is None
    assert rq.running_seal("move_away", {}, "move_away") is None
