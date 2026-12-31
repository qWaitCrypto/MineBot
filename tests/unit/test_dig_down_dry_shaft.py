"""A shaft refused for liquid beside it says where the liquid is and the nearest stand whose shaft meets none."""
from minebot.app.body_capability_tools import _dry_shaft_words
from minebot.contract.messages import ToolResult


def test_a_shaft_refused_for_water_beside_it_names_the_nearest_dry_stand():
    refused = ToolResult(False, "vertical_liquid_hazard", True, metrics={
        "liquid": {"count": 2, "cells": [{"pos": "133,62,-185", "fluid_kind": "water", "fluid_source": True},
                                         {"pos": "134,62,-184", "fluid_kind": "water", "fluid_source": True}]},
        "segment_end_y": 55, "dry_shaft_near": {"pos": [131, 63, -183], "blocks": 2.2}})
    said = _dry_shaft_words(refused).next_suggestion
    assert "133,62,-185, 134,62,-184" in said
    assert "down to Y=55" in said and "[131, 63, -183]" in said
    assert "2.2 blocks away" in said and "fall safety unknown" in said


def test_with_no_dry_stand_near_it_says_so_and_other_ends_are_untouched():
    refused = ToolResult(False, "vertical_liquid_hazard", True, metrics={"liquid": {"count": 1, "cells": []}})
    assert "No dry column found within 4 blocks" in _dry_shaft_words(refused).next_suggestion
    reached = ToolResult(True, "target_depth_reached", False, metrics={})
    assert _dry_shaft_words(reached) is reached


def test_only_observed_open_water_offers_an_alternative_to_digging():
    liquid = {"cells": [{"pos": "128,167,136", "fluid_kind": "water"}]}
    refused = ToolResult(False, "vertical_liquid_hazard", True, metrics={"liquid": liquid})
    assert "move_to" not in _dry_shaft_words(refused).next_suggestion
    liquid["surface"] = [128, 167, 136]
    hint = _dry_shaft_words(refused).next_suggestion
    assert "move_to(pos=[128, 167, 136], walk_only=True)" in hint
    assert "Route not checked" in hint and "No dry column" in hint
