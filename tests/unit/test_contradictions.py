"""contradictions.py on small synthetic traces: each kind fires on its case and stays quiet on its near misses."""
import json

from tools.levers import contradictions

T = 1000.0
THREATS_CREEPER = ("Nearest hostile mob: Creeper, 2 blocks away. What the Body sees: Creeper: health 20 of 20; "
                   "swelling to explode; 2 blocks away; not moving; facing the Body. 20 more hostile mobs within 54 blocks.")
SEAL_RULE = "Stop the current action and the Agent said: “seal in where the Body stands”. Do that now."


def write_run(tmp_path, rows, client_log=None, name="r1"):
    run = tmp_path / name
    (run / "session").mkdir(parents=True)
    rows = [(0.0, "body_progress", {"health": 20.0, "pos": [0, 64, 0]}), *rows]
    lines = [json.dumps({"seq": i, "ts": T + at, "session_id": "Bot", "event": event, **fields})
             for i, (at, event, fields) in enumerate(sorted(rows, key=lambda r: r[0]), 1)]
    (run / "session" / "trace.jsonl").write_text("\n".join(lines) + "\n")
    if client_log is not None:
        (run / "session" / "client.log").write_text(client_log)
    return run


def sample(at, x=0.0, y=64.0, z=0.0, health=20.0, source="action", mobs=()):
    entities = [{"type": kind, "dist": dist, "hostile": True, "pos": pos} for kind, dist, pos in mobs]
    return (at, "body_progress", {"health": health, "pos": [x, y, z], "source": source, "on_ground": True,
                                  "entities_near": entities, "sampled_at_ms": int((T + at) * 1000)})


def raw(at, tool, reason, success=True, call="plan-1", **metrics):
    return (at, "tool_raw_result", {"tool": tool, "tool_call_id": call, "arguments": {},
                                    "raw_result": {"reason": reason, "success": success, "metrics": metrics}})


def hurt_line(at, by, via, kind):
    return (f"[12:00:00] [Render thread/INFO] (Minecraft) [STDOUT]: [minebot-hurt] by={by} via={via} dist=1.0 "
            f"type=minecraft:{kind} run=none step= charged=false blocking=false t={int((T + at) * 1000)}\n")


def fall(at, before=20.0, after=17.0, x=0.0, z=0.0):
    """Health samples that show a blow at time at."""
    return [sample(at - 0.4, x, z=z, health=before), sample(at + 0.4, x, z=z, health=after)]


def decision(at, rid, answers, threats="", options=None, question="p"):
    questions = {question: {"criteria": options or {}}}
    return [(at - 0.4, "decision_request", {"request_id": rid, "payload": {"state": {"threats": threats},
                                                                           "questions": questions}}),
            (at, "decision_response", {"request_id": rid, "response": {"answers": answers}})]


def danger(probability):
    return {"choice": "in_danger" if probability >= 0.5 else "safe",
            "probabilities": {"in_danger": probability, "safe": 1 - probability}}


def kinds(tmp_path, rows, client_log=None):
    events, _ = contradictions.collect(write_run(tmp_path, rows, client_log))
    return [event["kind"] for event in events]


def test_a_claim_of_safety_then_a_blast_within_three_seconds_is_k1(tmp_path):
    rows = [raw(10.0, "move_away", "already_safe"), *fall(11.5)]
    log = hurt_line(11.5, "creeper", "creeper", "player_explosion")
    assert kinds(tmp_path, rows, log) == ["K1"]


def test_a_blow_after_the_window_or_a_failed_claim_is_not_k1(tmp_path):
    late = [raw(10.0, "move_away", "already_safe"), *fall(14.5)]
    assert kinds(tmp_path / "a", late, hurt_line(14.5, "zombie", "zombie", "mob_attack")) == []
    failed = [raw(10.0, "move_away", "no_route_found", success=False), *fall(11.5)]
    assert kinds(tmp_path / "b", failed, hurt_line(11.5, "zombie", "zombie", "mob_attack")) == []


def test_a_blow_that_kills_counts_though_health_is_full_again_after_the_respawn(tmp_path):
    rows = [raw(10.0, "move_away", "already_safe"), *fall(11.5, 20.0, 0.0), sample(12.2, health=20.0)]
    assert kinds(tmp_path, rows, hurt_line(11.5, "creeper", "creeper", "player_explosion")) == ["K1"]


def test_a_logged_blow_the_health_samples_do_not_show_is_no_hit(tmp_path):
    rows = [raw(10.0, "shelter_in_place", "shelter_sealed"), *fall(11.5, before=20.0, after=20.0)]
    assert kinds(tmp_path, rows, hurt_line(11.5, "skeleton", "arrow", "arrow")) == []


def arrival(at, goal):
    data = {"reason": "goal_reached", "final_x": goal[0], "final_y": goal[1], "final_z": goal[2]}
    return (at, "body_events", {"events": [{"name": "navigateDone", "seq": 1, "tick": 0, "data": data}]})


def test_footing_damage_after_a_reported_arrival_is_k2(tmp_path):
    goal = [5.5, 64.0, 5.5]
    rows = [sample(18.0, 5.5, 64.0, 5.5), sample(19.0, 5.5, 64.0, 5.5), arrival(25.0, goal), *fall(19.6, 20.0, 18.0, x=5.5, z=5.5)]
    events, _ = contradictions.collect(write_run(tmp_path, rows, hurt_line(19.6, "none", "none", "lava")))
    assert [e["kind"] for e in events] == ["K2"]
    assert events[0]["t_s"] == 18.0 and "fire_lava" in events[0]["b"] and events[0]["detail"]["reported_at"] == 25.0


def test_damage_already_going_on_or_far_from_the_goal_is_not_k2(tmp_path):
    goal = [5.5, 64.0, 5.5]
    burning = [*fall(15.5, 20.0, 19.0), sample(18.0, 5.5, 64.0, 5.5), sample(19.0, 5.5, 64.0, 5.5), arrival(25.0, goal),
               *fall(19.6, 19.0, 18.0, x=5.5, z=5.5)]
    log = hurt_line(15.5, "none", "none", "lava") + hurt_line(19.6, "none", "none", "lava")
    assert kinds(tmp_path / "a", burning, log) == []
    walked_on = [sample(18.0, 5.5, 64.0, 5.5), sample(19.0, 5.5, 64.0, 5.5), sample(19.5, 9.5, 64.0, 5.5),
                 sample(19.7, 9.5, 64.0, 5.5, health=18.0), arrival(25.0, goal)]
    assert kinds(tmp_path / "b", walked_on, hurt_line(19.6, "none", "none", "lava")) == []


def stall(at, item, activity, case="identical"):
    return (at, "work_stalled", {"item": item, "case": case, "activity_id": activity})


def finish(at, activity, inventory):
    return (at, "life_project_finished", {"activity_id": activity, "inventory_counts": inventory})


def test_a_stalled_item_offered_again_with_the_body_unchanged_is_k3(tmp_path):
    rows = [stall(100.0, "sleep", "a1"), finish(101.0, "a1", {"wool": 1}), sample(101.0),
            stall(102.5, "sleep", "a2"), finish(103.0, "a2", {"wool": 1}), sample(103.0),
            stall(104.5, "sleep", "a3"), finish(105.0, "a3", {"wool": 1}), sample(105.0)]
    events, _ = contradictions.collect(write_run(tmp_path, rows))
    assert [e["kind"] for e in events] == ["K3", "K3"]
    assert contradictions.episodes(events) == 1


def test_a_stall_after_the_body_changed_or_far_apart_is_not_k3(tmp_path):
    changed = [stall(100.0, "sleep", "a1"), finish(101.0, "a1", {"wool": 1}), sample(101.0),
               stall(102.5, "sleep", "a2"), finish(103.0, "a2", {"wool": 2}), sample(103.0)]
    assert kinds(tmp_path / "a", changed) == []
    apart = [stall(100.0, "sleep", "a1"), finish(101.0, "a1", {"wool": 1}), sample(101.0),
             stall(160.0, "sleep", "a2"), finish(161.0, "a2", {"wool": 1}), sample(161.0)]
    assert kinds(tmp_path / "b", apart) == []


def test_the_decision_saying_danger_while_the_body_says_sealed_is_k4(tmp_path):
    rows = [raw(30.4, "shelter_in_place", "shelter_sealed"), *decision(30.0, 7, {"d": danger(0.95)})]
    events, _ = contradictions.collect(write_run(tmp_path, rows))
    assert [(e["kind"], e["frame"]) for e in events] == [("K4", 7)]


def test_the_decision_saying_safe_while_the_body_could_not_get_away_is_k4(tmp_path):
    rows = [raw(30.4, "move_away", "outpaced", success=False), *decision(30.0, 8, {"d": danger(0.04)})]
    assert kinds(tmp_path, rows) == ["K4"]


def test_a_middling_answer_or_a_distant_result_is_not_k4(tmp_path):
    middling = [raw(30.4, "shelter_in_place", "shelter_sealed"), *decision(30.0, 7, {"d": danger(0.6)})]
    assert kinds(tmp_path / "a", middling) == []
    distant = [raw(33.0, "shelter_in_place", "shelter_sealed"), *decision(30.0, 7, {"d": danger(0.95)})]
    assert kinds(tmp_path / "b", distant) == []


def seal_frame(threats, text=SEAL_RULE, rid=21):
    answers = {"d": danger(0.97), "p": {"choice": "rule_2"}}
    return decision(50.0, rid, answers, threats, {"rule_2": text, "move_away": "Run from the hostile mobs."})


def test_a_seal_chosen_beside_a_swelling_creeper_with_no_word_of_it_is_k5(tmp_path):
    rows = [*seal_frame(THREATS_CREEPER), (50.1, "call_supervision_default_requested",
                                           {"choice": "rule_2", "tool": "shelter_in_place", "arguments": {"action": "seal"}})]
    events, _ = contradictions.collect(write_run(tmp_path, rows))
    assert [(e["kind"], e["frame"]) for e in events] == [("K5", 21)]
    assert "creeper 2" in events[0]["b"] and "swelling" in events[0]["b"]


def test_k5_stays_quiet_when_the_text_names_the_mob_the_mob_is_unseen_or_the_body_moves(tmp_path):
    named = SEAL_RULE + " The Creeper 2 blocks away can blast the Body from there."
    assert kinds(tmp_path / "a", seal_frame(THREATS_CREEPER, named)) == []
    unseen = THREATS_CREEPER.replace("swelling to explode; 2 blocks away; not moving",
                                     "2 blocks away; out of the Body's sight: blocks stand between them; not moving")
    assert kinds(tmp_path / "b", seal_frame(unseen)) == []
    far = THREATS_CREEPER.replace("swelling to explode; 2 blocks away", "9 blocks away")
    assert kinds(tmp_path / "c", seal_frame(far)) == []
    answers = {"d": danger(0.97), "p": {"choice": "move_away"}}
    running = decision(50.0, 22, answers, THREATS_CREEPER, {"move_away": "Run from the hostile mobs."})
    assert kinds(tmp_path / "d", running) == []


def test_a_rule_that_only_says_not_sealed_in_is_not_a_stay(tmp_path):
    text = "The Agent said: “when the Body is not sealed in and a zombie is near, fight it”. Do that now."
    threats = THREATS_CREEPER.replace("swelling to explode; 2 blocks away", "9 blocks away")
    assert kinds(tmp_path, seal_frame(threats, text)) == []


def walk_rows(source="action"):
    creeper = [10.0, 64.0, 0.0]
    return [sample(1.0, 0.0, source=source, mobs=[("creeper", 10.0, creeper)]),
            sample(3.0, 2.0, source=source, mobs=[("creeper", 8.0, creeper)]),
            sample(5.0, 4.0, source=source, mobs=[("creeper", 6.0, creeper)]),
            *fall(6.0, 20.0, 14.0, x=4.0)]


def test_a_walk_that_ends_in_a_creepers_reach_and_a_blast_is_k6(tmp_path):
    events, _ = contradictions.collect(write_run(tmp_path, walk_rows(), hurt_line(6.0, "creeper", "creeper", "player_explosion")))
    assert [e["kind"] for e in events] == ["K6"]
    assert events[0]["detail"]["by"] == "creeper" and events[0]["detail"]["moved"] == 4.0


def test_k6_needs_the_bodys_own_move(tmp_path):
    log = hurt_line(6.0, "creeper", "creeper", "player_explosion")
    assert kinds(tmp_path / "a", walk_rows(source="idle"), log) == []
    protective = [(0.5, "call_supervision_default_requested", {"choice": "move_away", "tool": "move_away"}),
                  *walk_rows(), raw(7.0, "move_away", "moved_away")]
    assert kinds(tmp_path / "b", protective, log) == []
    standing = [sample(1.0, 4.0, mobs=[("creeper", 6.0, [10.0, 64.0, 0.0])]), sample(3.0, 4.0),
                sample(5.0, 4.0, mobs=[("creeper", 6.0, [10.0, 64.0, 0.0])]), *fall(6.0, 20.0, 14.0, x=4.0)]
    assert kinds(tmp_path / "c", standing, log) == []


def test_mob_facts_read_the_frames_sentence_list():
    mobs = contradictions.mob_facts(THREATS_CREEPER)
    assert mobs == [{"name": "creeper", "dist": 2.0, "swelling": True, "unseen": False}]
    assert contradictions.in_reach(mobs[0])
    assert contradictions.mob_facts("Nothing hostile is near.") == []


def test_table_and_jsonl_output(tmp_path, capsys):
    rows = [raw(10.0, "move_away", "already_safe"), *fall(11.5)]
    run = write_run(tmp_path, rows, hurt_line(11.5, "creeper", "creeper", "player_explosion"))
    assert contradictions.main([str(run)]) == 0
    out = capsys.readouterr().out
    first = json.loads(out.splitlines()[0])
    assert first["kind"] == "K1" and first["run"] == "r1" and first["frame"] is None and "claim" not in first
    assert "K1" in out and "per hour" in out
    assert contradictions.main(["--table-only", str(tmp_path / "missing")]) == 0
