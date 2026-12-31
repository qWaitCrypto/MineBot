"""tools/levers/waste.py: each Body action gets one outcome, and idle inside the Agent's hold is counted apart."""
import gzip
import json

from tools.levers import waste


def write(tmp_path, events, gz=False):
    path = tmp_path / ("trace.jsonl.gz" if gz else "trace.jsonl")
    text = "\n".join(json.dumps({"event": name, "ts": ts, **fields}) for ts, name, fields in sorted(events, key=lambda e: e[0])) + "\n"
    if gz:
        with gzip.open(path, "wt") as f:
            f.write(text)
    else:
        path.write_text(text)
    return path


def act(t0, t1, tool, call, activity="a1"):
    return [(t0, "body_action_started", {"tool": tool, "tool_call_id": call, "activity_id": activity}),
            (t1, "body_action_finished", {"tool": tool, "tool_call_id": call, "activity_id": activity})]


def test_stalls_count_live_samples_only_and_keep_the_open_action_at_the_cut(tmp_path):
    def sample(ts, call, *, paused=False, failed=0, idle=0, held=False):
        return ts, 'body_progress', dict(tool_call_id=call, action_id=call, processes={'builder': True},
                                         builder_paused=paused, builder_held=held, pathing=False,
                                         path_events={'CALC_FAILED': failed}, navigation={'idle_ms': idle})
    path = write(tmp_path, [
        *act(0, 69, 'build_structure', 'build'), sample(1, 'build', paused=True, held=True),
        sample(6, 'build', paused=True), sample(7, 'build', paused=True), sample(8, 'build'),
        sample(9, 'build', paused=True), sample(67, 'build', paused=True),
        (75, 'body_action_started', dict(tool='clear_area', activity_id='p', tool_call_id='dig')),
        sample(76, 'dig', failed=1, idle=1000), sample(78, 'dig', failed=2, idle=3000),
        (79, 'world_edit', dict(tool_call_id='dig')), sample(80, 'dig', failed=2, idle=1000),
        sample(94, 'dig', failed=15, idle=15000), sample(105, 'dig', failed=26, idle=26000),
        (140, 'body_state', {})], gz=True)
    r = waste.report(path)
    pause, retry = r['stalls'][:2]
    assert (pause['tool'], pause['start'], pause['seconds'], pause['reason']) == (
        'build_structure', 9, 58, 'builder_paused')
    assert (retry['tool'], retry['start'], retry['end'], retry['failed_routes']) == ('clear_area', 80, 105, 24)
    assert r['no_action_min'] == 0.1


def test_static_work_uses_native_progress_and_the_requested_swim_goal(tmp_path):
    def progress(ts, call, idle, **fields):
        return ts, "body_progress", dict(tool_call_id=call, action_id=call, navigation={"idle_ms": idle}, **fields)

    rows = [*act(0, 75, "clear_area", "build")]
    active = {"processes": {"builder": True}}
    rows += [progress(1, "build", 200, **active), progress(13, "build", 12200, **active),
             progress(14, "build", 300, **active),  # A higher break fraction.
             (16, "world_edit", dict(tool_call_id="build", action_kind="clear")),
             progress(30, "build", 16300, **active),  # Editing the same cells didn't move the meter.
             progress(31, "build", 17300, builder_held=True, **active),
             progress(53, "build", 39300, builder_held=True, **active),
             progress(55, "build", 1000, pathing=True, **active),
             progress(74, "build", 20000, pathing=True, **active)]
    for i, goal in enumerate(["surface_and_hold", "go_ashore", "dive", "swim_to", None]):
        t = 80 + i * 30
        key = f"c{i}"
        pair = act(t, t + 25, "swim" if goal else "pillar_up", key)
        pair[0][2]["arguments"] = {"goal": goal}
        rows += [*pair, progress(t + 1, key, 500), progress(t + 22, key, 21500)]
    assert [(s["reason"], s["start"], s["end"]) for s in waste.scan(write(tmp_path, rows)).stalls] == [
        ("builder_static", 14, 30), ("ashore_static", 111, 132), ("pillar_static", 201, 222)]


def test_clearing_logs_from_one_position_is_progress_even_with_a_long_idle_meter(tmp_path):
    rows = act(0, 36, "collect_resource", "tree")
    for i in range(1, 36):
        rows.append((i, "body_progress", dict(tool_call_id="tree", action_id="a", processes={"builder": True},
                                                navigation={"idle_ms": 1000 * i})))
        if i % 4 == 0:
            rows.append((i, "world_edit", dict(tool_call_id="tree", action_kind="collectBlocks",
                                                op="break", before="oak_log", after="air", pos=[1, i, 1])))
    assert waste.scan(write(tmp_path, rows)).stalls == []


def test_an_effect_after_the_finish_line_still_judges_the_action(tmp_path):
    path = write(tmp_path, [
        *act(0.0, 60.0, "collect_resource", "c1"),
        (60.1, "work_step_effect", {"tool": "collect_resource", "activity_id": "a1", "effect": "changed",
                                    "said": "collect_resource(...) has ended normally."}),
        (120.0, "body_state", {}),
    ])
    r = waste.report(path)
    assert r["productive_min"] == 1.0 and r["failed_min"] == 0.0 and r["unjudged_min"] == 0.0
    assert r["no_action_min"] == 1.0


def test_a_failure_reason_is_read_from_the_effect_text(tmp_path):
    path = write(tmp_path, [
        (0.0, "work_step_effect", {"tool": "x", "activity_id": "other", "effect": "changed", "said": ""}),
        *act(0.0, 30.0, "explore_for", "c1"),
        (29.9, "work_step_effect", {"tool": "explore_for", "activity_id": "a1", "effect": "failed",
                                    "said": "explore_for(...) has ended. It reported failure: surface_required."}),
    ])
    [top] = waste.report(path)["top"]
    assert (top["kind"], top["tool"], top["reason"], top["n"]) == ("failed", "explore_for", "surface_required", 1)


def test_an_interruption_after_the_inventory_grew_is_kept_apart_from_one_that_gained_nothing(tmp_path):
    path = write(tmp_path, [
        (0.0, "body_progress", {"inventory_counts": {"coal": 1}}),
        *act(1.0, 31.0, "collect_resource", "c1"),
        (20.0, "body_progress", {"inventory_counts": {"coal": 4}}),
        (30.9, "work_step_effect", {"tool": "collect_resource", "activity_id": "a1", "effect": "failed",
                                    "said": "It reported failure: preempted."}),
        *act(40.0, 52.0, "move_to", "c2"),
        (51.9, "work_step_effect", {"tool": "move_to", "activity_id": "a1", "effect": "failed",
                                    "said": "It reported failure: stopped_by_decision."}),
    ])
    r = waste.report(path)
    assert r["interrupted_after_gain_min"] == 0.5 and r["interrupted_min"] == 0.2


def test_the_raw_result_judges_an_action_with_no_effect_line(tmp_path):
    path = write(tmp_path, [
        *act(0.0, 12.0, "move_to", "c1", activity=None),
        (11.9, "tool_raw_result", {"tool": "move_to", "tool_call_id": "c1",
                                   "raw_result": {"success": False, "reason": "deadline_exceeded"}}),
    ])
    [top] = waste.report(path)["top"]
    assert (top["kind"], top["reason"]) == ("failed", "deadline_exceeded")


def test_idle_inside_a_take_control_hold_is_held_idle(tmp_path):
    path = write(tmp_path, [
        (0.0, "ladder_held", {"by": "take_control"}),
        *act(0.0, 60.0, "discard_item", "c1"),
        (60.0, "work_step_effect", {"tool": "discard_item", "activity_id": "a1", "effect": "changed", "said": ""}),
        (180.0, "ladder_released", {"by": "resume"}),
        (240.0, "body_state", {}),
    ], gz=True)
    r = waste.report(path)
    assert r["held_min"] == 3.0 and r["held_idle_min"] == 2.0 and r["no_action_min"] == 3.0
