from minebot.app import reflex_question as rq


def test_ripe_and_unripe_crops_are_said_with_the_nearest_ripe_one():
    facts = {"crops": {"carrots": {"planted": 4, "ripe": 0},
                       "wheat": {"planted": 24, "ripe": 9, "nearest_ripe": [10, 64, -3], "dist": 4.6}},
             "bare_farmland": 2}
    words = rq.crops_sentence(facts)
    assert words == ("Crops within 12 blocks: carrots: 4 growing, none ripe yet; wheat: 24 growing, "
                     "9 ripe (the nearest at [10, 64, -3], 5 blocks away); 2 farmland blocks with nothing planted.")


def test_nothing_near_says_nothing():
    assert rq.crops_sentence({"crops": {}, "bare_farmland": 0}) is None
    assert rq.crops_sentence({}) is None


def test_idle_surroundings_carry_the_crops():
    facts = {"crops": {"wheat": {"planted": 3, "ripe": 3, "nearest_ripe": [1, 2, 3], "dist": 2}}}
    assert "wheat: 3 growing, 3 ripe" in rq.life_surroundings(facts)["crops"]
