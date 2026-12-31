"""A withheld arrow has geometry to report but never counts as a shot."""
import asyncio

from minebot.app import act_frame, body_program as bp, reflex_question as rq
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app.runner import _model_tool_payload
from tests.unit.test_body_program import FakeHost, Registry, _tool
from tests.unit.test_continuity import make_loop


def blocked():
    return dict(success=False, reason="no_clear_shot", metrics={
        "target_type": "blaze", "target_id": "b1", "target_pos": [198.6, 70.3, 251.2],
        "pos": [189, 67, 246], "shot_blocked_at": [192, 69, 247], "clear_shot_from": [194, 67, 250],
        "clear_shot_walk": 6.43, "shots": 0, "inventory_counts": {"quartz": 12}, "private": "hidden",
    })


def test_direct_receipt_retains_the_previous_shot_line_without_taking_a_walk():
    result = CallSupervisor._compact_result(blocked())
    answer = rq.protection_receipt("ranged_attack", result)
    assert "[192, 69, 247]" in answer
    assert "[194, 67, 250]" in answer
    assert "hidden" not in str(result)
    assert result["success"] is False and "walk to" not in answer.lower()


def test_reporting_a_held_shot_keeps_the_reason_and_reachable_stand():
    for observed in ({"shot_starts_in_target": True}, {"shot_blocked_at": [192, 69, 247]}):
        raw = blocked()
        raw["metrics"].pop("shot_blocked_at")
        raw["metrics"].update(observed)
        wire = _model_tool_payload("ranged_attack", raw, trace_ref="held")
        report = bp.Result.from_payload("ranged_attack", wire).report()
        cause = report["failure"]
        assert observed.items() <= cause.items()
        assert cause["shots"] == 0 and cause["clear_shot_from"] == [194, 67, 250]
        assert "hidden" not in str(cause)


def test_a_shot_check_belongs_to_its_target_and_expires_on_an_actual_release():
    loop = make_loop()
    shot = dict(target_id="b1", target_type="blaze", shot_id="old", age_s=.2, outcome="in_flight")
    prior = dict(health=20, health_before=20, last_shot=shot)
    loop._frame({"facts": prior})
    for _ in range(2):
        loop.observe_call_result("ranged_attack", {}, blocked())
    target = dict(id="b1", hostile=True, type="blaze", name="Blaze", dist=8, pos=[198, 70, 251], health=20)
    moved = dict(prior, position=[190, 67, 248], entities=[target])
    moved["last_shot"] = dict(shot, outcome="hit", age_s=2)
    facts = loop._frame({"facts": moved})["facts"]
    words = rq.shot_record_sentence(facts, target)
    assert "[194, 67, 250]" in words and "[189, 67, 246]" in words
    assert "1, 1 of them hit" in words
    assert len(loop._shot_log) == 1
    assert not rq.shot_record_sentence(facts, dict(target, id="b2"))
    assert "[194, 67, 250]" in str(act_frame.frame(facts, {}).request["state"]["threats"])
    loop.observe_call_result("ranged_attack", {}, {
        "success": True, "reason": "arrow_released", "metrics": {"target_id": "b1", "shots": 1}})
    after = loop._frame({"facts": moved})["facts"]
    assert "194" not in rq.shot_record_sentence(after, target)
    assert "[194, 67, 250]" in rq.shot_record_sentence(facts, target)


def test_obstruction_before_first_shot_never_adds_to_the_hit_rate_or_binds_a_different_target():
    loop = make_loop()
    raw = blocked()
    loop.observe_call_result("ranged_attack", {}, raw)
    now = loop._frame({"facts": {"health": 20}})["facts"]
    text = rq.shot_record_sentence(now, {"id": "b1", "name": "Blaze"})
    assert "[192, 69, 247]" in text and "already shot" not in text
    assert not loop._shot_log
    assert not rq.shot_record_sentence(now, {"id": "other", "name": "Blaze"})


def test_one_program_preserves_both_progress_and_the_latest_obstruction_after_the_last_retreat():
    functions = bp.program_functions(Registry(_tool("ranged_attack", {}), _tool("step", {})))
    code = "ranged_attack()\nranged_attack()\nranged_attack()\n" + "step()\n" * 12
    first = blocked()
    first["metrics"]["clear_shot_from"] = [199, 66, 249]
    def result(raw):
        return bp.Result.from_payload("ranged_attack", _model_tool_payload("ranged_attack", raw, trace_ref="a"))
    host = FakeHost({"ranged_attack": [result(first), result(blocked()),
                                       bp.Result(True, "arrow_released", tool="ranged_attack")]})
    run = bp.ProgramRun("p1", code, "defend the entrance")
    interpreter = bp.Interpreter(bp.parse_program(code, functions), run, host, functions,
                                 emit=lambda *a, **kw: None)
    asyncio.run(interpreter.run())
    summary = run.summary()
    assert summary["counts"]["steps"] == 15
    line = summary["shooting"]
    assert "[194, 67, 250]" in line and "[199, 66, 249]" not in line
    assert "2 blocked" in line and "1 released" in line
    assert "later" in line and "hidden" not in line
    assert "shooting" not in bp.ProgramRun("empty", "", "").summary()
