from minebot.app import reflex_question as rq


def test_how_long_the_air_lasts_is_said_in_words():
    facts = {"position": [0.0, 40.0, 0.0], "health": 7.0, "food": 15, "oxygen": 60, "oxygen_before": 80,
             "head_in_liquid": True, "entities": []}
    assert rq.air_left_words(facts) == "its air runs out in about 3 seconds, then it loses health every second"
    assert rq.air_left_words({**facts, "oxygen": 0}) == "its air is gone and it loses health every second"
    assert rq.air_left_words({**facts, "head_in_liquid": False}) == ""
    assert rq.air_left_words({**facts, "oxygen": 300}) == ""
    # A head just under on near-full air is not short of it yet.
    assert rq.air_left_words({**facts, "oxygen": 299}) == ""
