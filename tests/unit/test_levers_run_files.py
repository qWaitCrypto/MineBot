"""Every levers tool reads a run whose files were gzipped exactly as it reads the plain run."""
import gzip
import json
import re
import shutil

import pytest

from tools.levers import (accept, canary, contradiction_events, contradictions, failures, idle, ledger_metrics, no_work,
                          run_files, transitions)

T = 1000.0


def row(at, event, **fields):
    return {"ts": T + at, "session_id": "Bot", "event": event, **fields}


def sample(at, health, pathing=False):
    return row(at, "body_progress", health=health, pos=[0, 64, 0], pathing=pathing)


TRACE = [
    row(0, "body_state", dimension="minecraft:overworld", health=20),
    sample(1, 20), sample(4, 20, pathing=True), sample(6, 16, pathing=True), sample(8, 12), sample(9, 10),
    row(20, "work_stalled", item="bed", case="identical"),
    row(30, "body_events", source="turn_boundary", events=[{
        "name": "death", "seq": 1, "tick": 10, "bot": "Bot",
        "data": {"sampled_at_ms": int((T + 29) * 1000), "position": [1, 60, 2], "dimension": "minecraft:overworld",
                 "health": 0.0, "hurt_source": {"damage_type": "minecraft:player_explosion", "type": "creeper"}}}]),
    sample(40, 20), row(900, "body_state", dimension="minecraft:the_nether", health=20), sample(1500, 20),
]
HURT = (f"[12:00:00] [Render thread/INFO] (Minecraft) [STDOUT]: [minebot-hurt] by=ender_dragon via=area_effect_cloud "
        f"dist=3.0 type=minecraft:indirect_magic run=none step= charged=false blocking=false t={int((T + 7) * 1000)}\n")
FILES = {"session/trace.jsonl": "".join(json.dumps(dict(r, seq=i)) + "\n" for i, r in enumerate(TRACE, 1)),
         "session/client.log": HURT * 3,
         "model-inputs.jsonl": json.dumps({"ts": T, "agent": "Bot", "input": []}) + "\n"}


@pytest.fixture
def runs(tmp_path):
    """The same run twice, under the same name: once plain, once with every file gzipped and the plain one gone."""
    plain, packed = tmp_path / "plain" / "r1", tmp_path / "packed" / "r1"
    for rel, text in FILES.items():
        (plain / rel).parent.mkdir(parents=True, exist_ok=True)
        (plain / rel).write_text(text)
        (packed / rel).parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(packed / f"{rel}.gz", "wt") as stream:
            stream.write(text)
    assert not list(packed.rglob("*.jsonl")) and not list(packed.rglob("*.log"))
    return plain, packed


ENTRIES = {
    "idle": lambda run: idle.main([str(run), "--json"]),
    "failures": lambda run: failures.main([str(run)]),
    "accept": lambda run: accept.main([str(run), "--json"]),
    "contradictions": lambda run: contradictions.main([str(run)]),
    "contradiction_events": lambda run: contradiction_events.main([str(run), "--json"]),
    "ledger_metrics": lambda run: ledger_metrics.main([str(run)]),
    "transitions": lambda run: transitions.main([str(run), "--json"]),
    "no_work": lambda run: no_work.main([str(run), "--json"]),
    "canary": lambda run: canary.main([str(run), "--no-probe"]),
}


@pytest.mark.parametrize("tool", ENTRIES)
def test_a_gzipped_run_gives_the_same_output_as_the_plain_run(runs, capsys, tool):
    outputs = []
    for run in runs:
        code = ENTRIES[tool](run)
        text = capsys.readouterr().out.replace(str(run), "RUN")
        outputs.append((code, re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", "NOW", text)))
    assert outputs[0][1].strip()
    assert outputs[1] == outputs[0]


def test_the_gzipped_client_log_still_names_the_source_of_a_hurt_burst(runs):
    bursts = [r for r in failures.collect(runs[1]) if r["kind"] == "hurt_burst"]
    assert [(b["source_type"], b["class"]) for b in bursts] == [("ender_dragon", "hurting_place")]


def test_the_gzipped_trace_spans_the_whole_run(runs):
    assert idle.trace_bounds(run_files.trace(runs[1])) == idle.trace_bounds(run_files.trace(runs[0])) == (T, T + 1500)


@pytest.mark.parametrize("locate", [run_files.trace, run_files.client_log, run_files.model_inputs])
def test_each_file_reads_the_same_lines_plain_or_gzipped(runs, locate):
    plain, packed = (locate(run) for run in runs)
    assert packed.suffix == ".gz" and plain.suffix != ".gz"
    with run_files.open_text(plain) as a, run_files.open_text(packed) as b:
        assert a.read() == b.read()


def test_a_session_dir_or_the_trace_file_itself_works_too(runs):
    packed = runs[1]
    assert run_files.trace(packed / "session") == run_files.trace(packed / "session" / "trace.jsonl.gz") \
        == packed / "session" / "trace.jsonl.gz"


def test_a_run_without_client_log_or_model_inputs_has_none_and_one_without_a_trace_raises(runs, tmp_path):
    plain = runs[0]
    (plain / "session" / "client.log").unlink()
    (plain / "model-inputs.jsonl").unlink()
    assert run_files.client_log(plain) is None and run_files.model_inputs(plain) is None
    with pytest.raises(FileNotFoundError):
        run_files.trace(tmp_path / "empty")
