from minebot.body.terrain_summary import terrain_summary


def block(x, y, z, kind, state="SOLID", **extra):
    return {"x": x, "y": y, "z": z, "type": f"minecraft:{kind}", "state": state, **extra}


def test_standable_heights_drops_and_hazards_are_summarized():
    cells = [
        block(0, 63, 0, "stone"), block(0, 64, 0, "air", "CLEAR"), block(0, 65, 0, "air", "CLEAR"),
        block(1, 61, 0, "stone"), block(1, 62, 0, "air", "CLEAR"), block(1, 63, 0, "air", "CLEAR"),
        block(2, 63, 0, "stone"), block(2, 64, 0, "lava", "CLEAR", fluid="lava"),
        block(2, 65, 0, "air", "CLEAR"),
        block(0, 63, 1, "stone"), block(0, 64, 1, "fire", "CLEAR"), block(0, 65, 1, "air", "CLEAR"),
        # A column with no headroom is not standable.
        block(1, 63, 1, "stone"), block(1, 64, 1, "stone"), block(1, 65, 1, "stone"),
    ]
    summary = terrain_summary(cells)
    assert summary["x0"] == 0 and summary["z0"] == 0 and summary["width"] == 3 and summary["depth"] == 2
    assert summary["feet"] == [[64, 62, None], [None, None, None]]
    assert summary["drop"] == [[2, 0, None], [None, None, None]]
    assert summary["lava"] == [[2, 64, 0]] and summary["lava_count"] == 1
    assert summary["fire"] == [[0, 64, 1]] and summary["fire_count"] == 1


def test_unread_and_unplaced_samples_do_not_become_terrain():
    assert terrain_summary([]) is None
    assert terrain_summary([{"type": "minecraft:stone"}]) is None
    assert terrain_summary([{**block(0, 63, 0, "stone"), "observed": False}]) is None


def test_walk_steps_both_ways_and_checks_the_lower_ceiling():
    from minebot.body.terrain_summary import level_walks

    def route(heights, obstruction=None, complete=True):
        cells = [block(x, y, 0, "stone") if y < height or (x, y) == obstruction
                 else block(x, y, 0, "air", "CLEAR")
                 for x, height in enumerate(heights) for y in range(62, 67)]
        entity = {"pos": [len(heights)-1, heights[-1], 0]}
        return next(level_walks(cells, (0, 64, 0), [entity], complete))

    assert route([64, 65]) == {"pos": [1, 65, 0], "same_level": False, "level_walk": True}
    assert route([64, 63, 64, 65, 64])["level_walk"] is True
    assert route([64, 65], (0, 66))["level_walk"] is False
    assert route([64, 63], (1, 65))["level_walk"] is False
    assert route([64, 65, 63])["level_walk"] is False
    assert route([64, 65, 63], complete=False)["level_walk"] is None
    assert route([64, 66])["level_walk"] is None


def test_walk_sample_reaches_24_without_exceeding_one_client_read():
    from minebot.body.terrain_summary import level_walks, walk_sample

    sample = walk_sample((0, 64, 0), 48)["cells"]
    assert len(sample) <= 8192 and [16, 64, 16] in sample
    blocks = [block(x, y, z, "stone") if y < 64 else block(x, y, z, "air", "CLEAR")
              for x, y, z in sample]
    targets = [{"pos": [24, 64, 0]}, {"pos": [25, 64, 0]}, {"pos": [17, 64, 17]}]
    assert [r["level_walk"] for r in level_walks(blocks, (0, 64, 0), targets, True)] == [True, None, None]
