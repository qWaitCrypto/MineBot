"""canary.py on small fake runs: each check passes on a sound run and fails on its own defect."""
import json
import os

import pytest

from tools.levers import canary

T = 1000.0


def make_run(tmp_path, *, responses=60, unanswered=0, model="subq-snap-1.3", difficulty="easy",
             effort="high", chosen="deep", classes="marker", fallbacks=0):
    run = tmp_path / "a-run"
    (run / "session").mkdir(parents=True)
    srv = tmp_path / "srv"
    srv.mkdir()
    (srv / "server.properties").write_text(f"level-name=x\ndifficulty={difficulty}\n")
    wt = tmp_path / "wt"
    (wt / "minecraft/client/body/src").mkdir(parents=True)
    (wt / "minecraft/client/body/build/classes").mkdir(parents=True)
    os.system(f"git -C {wt} init -q && git -C {wt} -c user.email=a@b -c user.name=n commit -q --allow-empty -m x")
    head = canary._git(str(wt), "rev-parse", "HEAD")
    cls = wt / "minecraft/client/body/build/classes"
    src = wt / "minecraft/client/body/src/A.java"
    src.write_text("class A {}")
    (cls / "A.class").write_text("x")
    if classes == "marker":
        (cls / ".minebot-commit").write_text(head + "\n")
    elif classes == "stale-marker":
        (cls / ".minebot-commit").write_text("0" * 40 + "\n")
    elif classes == "stale-mtime":
        os.utime(cls / "A.class", (T, T))
        os.utime(src, (T + 100, T + 100))
    elif classes == "fresh-mtime":
        os.utime(src, (T, T))
        os.utime(cls / "A.class", (T + 100, T + 100))
    envf = tmp_path / "prov.env"
    envf.write_text("MINEBOT_LLM_MODEL=m\n")
    (run / "launch.sh").write_text(
        f"#!/usr/bin/env bash\ncd {wt}\nexport MINEBOT_DECISION_URL=http://127.0.0.1:1/v1/systemone\n"
        f"export MINEBOT_DECISION_MODEL=subq-snap-1.3\n  --env-file {envf} \\\n")
    (run / "code.txt").write_text(f"{head[:7]} msg\ncommit {head}\nslot A server {srv} port 1 ipc 2\n")
    rows = [{"ts": T, "event": "agent_effort", "chosen": chosen, "effort": effort},
            {"ts": T, "event": "agent_effort", "chosen": "short", "effort": "low"}]
    for i in range(responses):
        if i < unanswered:
            rows.append({"ts": T + i, "event": "decision_response", "response": None, "choice": "unknown"})
        else:
            rows.append({"ts": T + i, "event": "decision_response", "choice": "stay",
                         "response": {"answers": {}, "model": model}})
    rows.append({"ts": T + 1, "event": "decision_response", "cached": True, "response": {"model": "other"}})
    rows += [{"ts": T + 2, "event": "decision_unavailable_fallback"}] * fallbacks
    (run / "session" / "trace.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    return run, head


def levels(rep):
    return {name: level for level, name, _ in rep.lines}


def test_sound_run_passes(tmp_path):
    run, head = make_run(tmp_path)
    rep = canary.run_canary(str(run), expect_commit=head[:8], expect_model="subq-snap-1.3", expect_effort="high",
                            probe=False)
    assert not rep.failed, rep.text()
    assert levels(rep)["classes"] == "PASS"
    assert canary.main([str(run), "--expect-model", "subq-snap-1.3", "--no-probe"]) == 0


def test_wrong_commit_fails(tmp_path):
    run, _ = make_run(tmp_path)
    rep = canary.run_canary(str(run), expect_commit="deadbeef", probe=False)
    assert levels(rep)["commit"] == "FAIL"
    assert canary.main([str(run), "--expect-commit", "deadbeef", "--no-probe"]) == 1


@pytest.mark.parametrize("classes,level", [("stale-marker", "FAIL"), ("stale-mtime", "WARN"), ("fresh-mtime", "PASS")])
def test_classes(tmp_path, classes, level):
    run, _ = make_run(tmp_path, classes=classes)
    assert levels(canary.run_canary(str(run), probe=False))["classes"] == level


def test_wrong_model_fails_and_cached_is_ignored(tmp_path):
    run, _ = make_run(tmp_path, model="other-model")
    rep = canary.run_canary(str(run), expect_model="subq-snap-1.3", probe=False)
    assert levels(rep)["decision-model"] == "FAIL"
    run2, _ = make_run(tmp_path / "b")
    assert levels(canary.run_canary(str(run2), expect_model="subq-snap-1.3", probe=False))["decision-model"] == "PASS"


def test_unanswered_rate(tmp_path):
    run, _ = make_run(tmp_path, responses=100, unanswered=3)
    assert levels(canary.run_canary(str(run), probe=False))["decision-unanswered"] == "FAIL"
    run2, _ = make_run(tmp_path / "b", responses=100, unanswered=1)
    assert levels(canary.run_canary(str(run2), probe=False))["decision-unanswered"] == "PASS"
    run3, _ = make_run(tmp_path / "c", responses=20, unanswered=20)
    assert levels(canary.run_canary(str(run3), probe=False))["decision-unanswered"] == "WARN"


def test_fallbacks(tmp_path):
    run, _ = make_run(tmp_path, responses=100, fallbacks=12)
    assert levels(canary.run_canary(str(run), probe=False))["decision-fallbacks"] == "FAIL"
    run2, _ = make_run(tmp_path / "b", responses=100, fallbacks=5)
    assert levels(canary.run_canary(str(run2), probe=False))["decision-fallbacks"] == "WARN"


def test_peaceful_fails(tmp_path):
    run, _ = make_run(tmp_path, difficulty="peaceful")
    assert levels(canary.run_canary(str(run), probe=False))["difficulty"] == "FAIL"


def test_effort(tmp_path):
    run, _ = make_run(tmp_path, effort="medium")
    assert levels(canary.run_canary(str(run), expect_effort="high", probe=False))["effort"] == "FAIL"
    run2, _ = make_run(tmp_path / "b", effort="xhigh", chosen="requested")
    assert levels(canary.run_canary(str(run2), probe=False))["effort"] == "FAIL"
    run3, _ = make_run(tmp_path / "c")
    assert levels(canary.run_canary(str(run3), expect_effort="high", probe=False))["effort"] == "PASS"


def test_probe(tmp_path, monkeypatch):
    run, _ = make_run(tmp_path)
    seen = {}

    def fake(url, model, key_file, timeout=20.0):
        seen["model"] = model
        return seen.setdefault("status", 200), "{}"

    monkeypatch.setattr(canary, "probe_decision", fake)
    assert levels(canary.run_canary(str(run)))["decision-probe"] == "PASS"
    assert seen["model"] == "subq-snap-1.3"
    monkeypatch.setattr(canary, "PROBE_PAUSE_S", 0.0)
    calls = []
    monkeypatch.setattr(canary, "probe_decision", lambda *a, **k: (calls.append(1), (401, "no"))[1])
    assert levels(canary.run_canary(str(run)))["decision-probe"] == "FAIL"
    assert len(calls) == 3
    answers = iter([(502, "x"), (200, "{}")])
    monkeypatch.setattr(canary, "probe_decision", lambda *a, **k: next(answers))
    assert levels(canary.run_canary(str(run)))["decision-probe"] == "PASS"


def test_probe_body_has_two_options():
    assert len(canary.PROBE_QUESTIONS["q"]["criteria"]) == 2


def test_window_keeps_first_seconds(tmp_path):
    run, _ = make_run(tmp_path, responses=100, unanswered=0)
    assert len(canary.read_trace(str(run), window_s=10)) < len(canary.read_trace(str(run)))
