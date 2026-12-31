"""Start canary for one run: is the environment the run was meant to have?

usage: python -m tools.levers.canary RUN_DIR [--expect-commit C] [--expect-model M] [--expect-effort E]
                                     [--window SECONDS] [--no-probe]

Reads the run's trace/session (RUN_DIR/session/trace.jsonl, or .gz), launch.sh, code.txt and the slot server's
server.properties, and prints PASS / WARN / FAIL lines. Exit 1 on a hard failure (FAIL), else 0.
Checks: (a) the client classes belong to the run's commit, (b) every Decision answer names the expected model,
(c) the Decision link answers (unanswered rate, fallbacks), (d) the server is not peaceful,
(e) every Agent request ran at the deep or short level the Body's state picked, the deep one the arm's, (f) one 2-option probe to the Decision
service answers 200. Standard library only, so it runs on every kit machine.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

from tools.levers import run_files

UNANSWERED_MAX = 0.02
UNANSWERED_MIN_RESPONSES = 50
FALLBACK_FAIL = 0.10  # a fallback follows an unanswered request: the unanswered rate is the hard limit, this one only catches a dead link
STALE_SLACK_S = 5.0
PROBE_TRIES = 3
PROBE_PAUSE_S = 25.0  # a single Decision hiccup must not stop a run: three tries over about a minute
SRC_ROOTS = ("minecraft/client/body/src", "minecraft/server/bridge/src", "minecraft/server/common/src",
             "minecraft/camera/client/src", "minecraft/camera/protocol/src")

PROBE_STATE = {"body": "Health is 20 of 20. Hunger is 20 of 20. Air supply is full.", "daylight": "It is day."}
PROBE_QUESTIONS = {"q": {"type": "choice", "instructions": "Choose what the Body does next.", "criteria": {
    "stay": "Stay where the Body is and wait for the next step.",
    "eat": "Eat the cooked meat in the inventory; the Body is hungry."}}}


class Report:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str, str]] = []

    def add(self, level: str, name: str, msg: str) -> None:
        self.lines.append((level, name, msg))

    @property
    def failed(self) -> bool:
        return any(level == "FAIL" for level, _, _ in self.lines)

    def text(self) -> str:
        return "\n".join(f"{level} {name}: {msg}" for level, name, msg in self.lines)


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def read_trace(run_dir: str, window_s: float = 0.0) -> list[dict]:
    rows: list[dict] = []
    t0 = None
    try:
        stream = run_files.open_text(run_files.trace(run_dir))
    except OSError:
        return rows
    with stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            ts = row.get("ts")
            if isinstance(ts, (int, float)):
                t0 = ts if t0 is None else t0
                if window_s and ts - t0 > window_s:
                    break
            rows.append(row)
    return rows


def launch_exports(run_dir: str) -> dict[str, str]:
    """NAME=value of the export lines of launch.sh (shell quoting undone for the simple cases)."""
    out: dict[str, str] = {}
    for m in re.finditer(r"^export ([A-Za-z_][A-Za-z0-9_]*)=(.*)$", _read(os.path.join(run_dir, "launch.sh")), re.M):
        value = m.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[m.group(1)] = value.replace("\\", "")
    return out


def code_info(run_dir: str) -> dict[str, str]:
    text = _read(os.path.join(run_dir, "code.txt"))
    info: dict[str, str] = {}
    first = text.splitlines()[0].split() if text.strip() else []
    if first:
        info["short"] = first[0]
    m = re.search(r"^commit ([0-9a-f]{7,40})", text, re.M)
    if m:
        info["commit"] = m.group(1)
    m = re.search(r"^slot (\S+) server (\S+)", text, re.M)
    if m:
        info["slot"], info["server"] = m.group(1), m.group(2)
    m = re.search(r"classes compiled in slot (\S+) at ([0-9a-f]{7,40})", text)
    if m:
        info["classes_commit"] = m.group(2)
    return info


def worktree_of(run_dir: str) -> str:
    m = re.search(r"^cd (\S+)", _read(os.path.join(run_dir, "launch.sh")), re.M)
    return m.group(1) if m else ""


def _git(wt: str, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", wt, *args], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _same_commit(a: str, b: str) -> bool:
    n = min(len(a), len(b))
    return n >= 7 and a[:n] == b[:n]


def _newest_mtime(root: str, suffix: str) -> float:
    newest = 0.0
    for base, _dirs, names in os.walk(root):
        for name in names:
            if name.endswith(suffix):
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(base, name)))
                except OSError:
                    pass
    return newest


def check_commit(rep: Report, run_dir: str, expect_commit: str) -> None:
    info = code_info(run_dir)
    wt = worktree_of(run_dir)
    head = _git(wt, "rev-parse", "HEAD") if wt else ""
    if not head:
        head = info.get("commit", "")
    if not head:
        rep.add("WARN", "commit", "the run's worktree commit is unknown (no worktree, no commit line in code.txt)")
        return
    if expect_commit:
        if _same_commit(head, expect_commit):
            rep.add("PASS", "commit", f"worktree at {head[:8]}")
        else:
            rep.add("FAIL", "commit", f"worktree at {head[:8]}, expected {expect_commit[:8]}")
    else:
        rep.add("PASS", "commit", f"worktree at {head[:8]} (no expectation given)")
    classes = os.path.join(wt, "minecraft/client/body/build/classes") if wt else ""
    marker = _read(os.path.join(classes, ".minebot-commit")).strip() if classes else ""
    if marker:
        ok = _same_commit(head, marker)
        rep.add("PASS" if ok else "FAIL", "classes", f"compiled at {marker[:8]}, worktree {head[:8]}" if not ok
                else f"compiled at {marker[:8]} (marker)")
    elif info.get("classes_commit"):
        ok = _same_commit(head, info["classes_commit"])
        rep.add("PASS" if ok else "FAIL", "classes", f"code.txt says compiled at {info['classes_commit'][:8]}, "
                f"worktree {head[:8]}" if not ok else f"compiled at {info['classes_commit'][:8]} (code.txt)")
    elif classes and os.path.isdir(classes):
        class_t = _newest_mtime(classes, ".class")
        src_t = max((_newest_mtime(os.path.join(wt, root), ".java") for root in SRC_ROOTS), default=0.0)
        if not class_t:
            rep.add("WARN", "classes", "no .class files built yet")
        elif src_t > class_t + STALE_SLACK_S:
            rep.add("WARN", "classes", f"a Java source is {src_t - class_t:.0f} s newer than the newest class: maybe a stale build (no commit marker, so not a failure)")
        else:
            rep.add("PASS", "classes", "no Java source is newer than the built classes (no commit marker)")
    else:
        rep.add("WARN", "classes", "no build/classes in the worktree and no marker")


def check_decision(rep: Report, rows: list[dict], expect_model: str, run_dir: str) -> None:
    exports = launch_exports(run_dir)
    model = expect_model or exports.get("MINEBOT_DECISION_MODEL", "")
    responses = [r for r in rows if r.get("event") == "decision_response" and not r.get("cached")]
    answered = [r for r in responses if isinstance(r.get("response"), dict)]
    unanswered = len(responses) - len(answered)
    fallbacks = sum(1 for r in rows if r.get("event") == "decision_unavailable_fallback")
    if model:
        seen: dict[str, int] = {}
        for r in answered:
            name = r["response"].get("model")
            seen[str(name)] = seen.get(str(name), 0) + 1
        wrong = {k: v for k, v in seen.items() if k != model}
        if wrong:
            rep.add("FAIL", "decision-model", f"expected {model}, answers name {wrong}")
        elif seen:
            rep.add("PASS", "decision-model", f"{sum(seen.values())} answers, all {model}")
        else:
            rep.add("FAIL", "decision-model", "no answered decision yet")
    else:
        rep.add("WARN", "decision-model", "no expected model (give --expect-model or MINEBOT_DECISION_MODEL in launch.sh)")
    total = len(responses)
    rate = unanswered / total if total else 0.0
    if total >= UNANSWERED_MIN_RESPONSES and rate > UNANSWERED_MAX:
        rep.add("FAIL", "decision-unanswered", f"{unanswered}/{total} = {rate:.1%} unanswered (limit {UNANSWERED_MAX:.0%})")
    elif total >= UNANSWERED_MIN_RESPONSES:
        rep.add("PASS", "decision-unanswered", f"{unanswered}/{total} = {rate:.1%} unanswered")
    else:
        rep.add("WARN", "decision-unanswered", f"only {total} responses so far ({unanswered} unanswered): rate not judged")
    if total >= UNANSWERED_MIN_RESPONSES and fallbacks > FALLBACK_FAIL * total:
        rep.add("FAIL", "decision-fallbacks", f"{fallbacks} decision_unavailable_fallback in {total} responses")
    elif total >= UNANSWERED_MIN_RESPONSES and fallbacks > UNANSWERED_MAX * total:
        rep.add("WARN", "decision-fallbacks", f"{fallbacks} decision_unavailable_fallback in {total} responses")
    else:
        rep.add("PASS", "decision-fallbacks", f"{fallbacks} decision_unavailable_fallback in {total} responses")


def check_difficulty(rep: Report, run_dir: str) -> None:
    info = code_info(run_dir)
    values = {}
    if info.get("server"):
        m = re.search(r"^difficulty=(\S+)", _read(os.path.join(info["server"], "server.properties")), re.M)
        if m:
            values["server.properties"] = m.group(1)
    m = re.search(r"^difficulty (\S+)", _read(os.path.join(run_dir, "replay.txt")), re.M)
    if m:
        values["replay.txt"] = m.group(1)
    if not values:
        rep.add("WARN", "difficulty", "no server.properties and no replay.txt to read it from")
    elif any(v.lower() in ("peaceful", "0") for v in values.values()):
        rep.add("FAIL", "difficulty", f"peaceful: {values}")
    else:
        rep.add("PASS", "difficulty", ", ".join(f"{k} {v}" for k, v in values.items()))


def check_effort(rep: Report, rows: list[dict], expect_deep: str) -> None:
    """Each Agent request's effort is the mechanism's (minebot/app/effort_routing.py): deep or short, never another
    kind; with an expectation, the deep level is the arm's."""
    picked: dict[tuple[str, str], int] = {}
    for row in rows:
        if row.get("event") == "agent_effort":
            key = (str(row.get("chosen")), str(row.get("effort")))
            picked[key] = picked.get(key, 0) + 1
    said = ", ".join(f"{kind} {effort} x{n}" for (kind, effort), n in sorted(picked.items()))
    deep = {effort for kind, effort in picked if kind == "deep"}
    if not picked:
        rep.add("WARN", "effort", "no agent_effort event yet")
    elif {kind for kind, _ in picked} - {"deep", "short"}:
        rep.add("FAIL", "effort", f"requests at a level the Body's state did not pick: {said}")
    elif expect_deep and deep - {expect_deep}:
        rep.add("FAIL", "effort", f"deep requests ran at {sorted(deep)}, the arm expects {expect_deep}: {said}")
    else:
        rep.add("PASS", "effort", said + (f", deep expected {expect_deep}" if expect_deep else ""))


def probe_decision(url: str, model: str, key_file: str, timeout: float = 20.0) -> tuple[int, str]:
    body = {"state": PROBE_STATE, "questions": PROBE_QUESTIONS}
    if model:
        body["model"] = model
    headers = {"Content-Type": "application/json"}
    if key_file:
        headers["Authorization"] = "Bearer " + _read(key_file).strip()
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(300).decode("utf-8", "replace")
    except (OSError, ValueError) as exc:
        return 0, f"{type(exc).__name__}: {exc}"


def check_probe(rep: Report, run_dir: str, expect_model: str) -> None:
    exports = launch_exports(run_dir)
    url = exports.get("MINEBOT_DECISION_URL", "")
    if not url:
        rep.add("WARN", "decision-probe", "no MINEBOT_DECISION_URL in launch.sh")
        return
    model = expect_model or exports.get("MINEBOT_DECISION_MODEL", "")
    for attempt in range(PROBE_TRIES):
        status, body = probe_decision(url, model, exports.get("MINEBOT_DECISION_API_KEY_FILE", ""))
        if status == 200:
            break
        if attempt + 1 < PROBE_TRIES:
            time.sleep(PROBE_PAUSE_S)
    if status == 200:
        rep.add("PASS", "decision-probe", f"2-option request answered 200 by {url.split('/')[2]} (try {attempt + 1})")
    else:
        rep.add("FAIL", "decision-probe", f"2-option request to {url.split('/')[2]} gave {status}: {body[:120]}")


def run_canary(run_dir: str, expect_commit: str = "", expect_model: str = "", expect_effort: str = "",
               window_s: float = 0.0, probe: bool = True) -> Report:
    rep = Report()
    rows = read_trace(run_dir, window_s)
    if not rows:
        rep.add("FAIL", "trace", f"no trace with events under {run_dir}")
    elif rows[-1].get("ts") and rows[0].get("ts"):
        rep.add("PASS", "trace", f"{len(rows)} events over {rows[-1]['ts'] - rows[0]['ts']:.0f} s")
    check_commit(rep, run_dir, expect_commit)
    check_decision(rep, rows, expect_model, run_dir)
    check_difficulty(rep, run_dir)
    check_effort(rep, rows, expect_effort)
    if probe:
        check_probe(rep, run_dir, expect_model)
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("run_dir")
    ap.add_argument("--expect-commit", default="")
    ap.add_argument("--expect-model", default="")
    ap.add_argument("--expect-effort", default="")
    ap.add_argument("--window", type=float, default=0.0, help="only the first N seconds of the trace")
    ap.add_argument("--no-probe", action="store_true")
    args = ap.parse_args(argv)
    rep = run_canary(args.run_dir.rstrip("/"), args.expect_commit, args.expect_model, args.expect_effort,
                     args.window, not args.no_probe)
    print(rep.text())
    print("CANARY-" + ("FAIL" if rep.failed else "PASS") + " " + time.strftime("%F %T"))
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
