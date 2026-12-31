"""Evidence for a human, with no computed win/loss or player grade."""

from __future__ import annotations

import gzip
import html
import json
import re
import time
from collections import Counter
from pathlib import Path


def read(path, default=None):
    return json.loads(path.read_text()) if path.is_file() else default


def rows(path):
    if not path.is_file():
        path = path.with_name(path.name + ".gz")
    if not path.is_file():
        return
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as stream:
        for line in stream:
            if line.endswith("\n"):
                yield json.loads(line)


def placement_log(path, first, death_at):
    """Keep the click position, not just the post-placement position."""
    strict = None
    contacts = []
    if path.exists():
        with path.open(errors="replace") as lines:
            for line in lines:
                if "MINEBOT_BODY strictPlacement=" in line:
                    strict = line.split("strictPlacement=", 1)[1].strip()
                _, marker, payload = line.partition("MINEBOT_PHASE_A terminal ")
                if (
                    not marker
                    or not payload.endswith("\n")
                    or '"placeBlock"' not in payload
                ):
                    continue
                r = json.loads(payload)
                if r.get("action_kind") != "placeBlock":
                    continue
                at = r["sampled_at_ms"] / 1000
                if death_at and at > death_at:
                    continue
                contact = r.get("block_contact") or {}
                contacts.append(
                    [
                        round(at - first, 1),
                        contact.get("body_position"),
                        contact.get("clicked"),
                        contact.get("face"),
                        (contact.get("after") or {}).get("pos"),
                        r.get("reason"),
                    ]
                )
    return strict, contacts


def observe(d):
    c = read(d / "resolved.json") or read(d / "case.json")
    state = read(d / "state.json", {})
    first = state.get("login", state.get("start", 0))
    events = []
    metrics = Counter()
    t0 = None
    death_at = None
    choices = {}
    for r in rows(d / "session/trace.jsonl"):
        t = round(r["ts"] - first, 1)
        e = r["event"]
        seq = r.get("seq")
        if e == "reflex_death":
            death_at = r["ts"]
            events.append([t, seq, "现场", "生命结束", "以下重生不计入本局"])
            break
        if e == "llm_start":
            t0 = r["ts"]
        if e == "model_usage" and r.get("effort"):
            metrics["模型请求"] += 1
            u = r.get("usage") or {}
            metrics["输出 token"] += u.get("output_tokens", 0)
            if (details := u.get("output_tokens_details")) and details.get(
                "reasoning_tokens"
            ):
                metrics["推理 token"] += details["reasoning_tokens"]
            if t0:
                events.append([t, seq, "推理", r["effort"], f"{r['ts'] - t0:.1f}s"])
                t0 = None
        if e == "model_tool_call":
            if r.get("tool") == "wait":
                metrics["wait"] += 1
            arg = r.get("arguments_summary", "")
            if isinstance(arg, str):
                try:
                    arg = json.loads(arg)
                except ValueError:
                    pass
            if isinstance(arg, dict):
                arg = (
                    arg.get("intent")
                    or arg.get("summary")
                    or arg.get("disposition")
                    or ""
                )
            events.append([t, seq, "选择", r["tool"], str(arg)[:350]])
        if e == "decision_request":
            act = r["payload"].get("questions", {}).get("act", {})
            if act.get("criteria"):
                choices[r["request_id"]] = list(act["criteria"])
        if e in ("decision_response", "decision_abandoned"):
            opts = choices.pop(r.get("request_id"), None)
            if opts:
                events.append(
                    [
                        t,
                        seq,
                        "战术",
                        r.get("choice", "未采用"),
                        "可选 " + " / ".join(opts),
                    ]
                )
        if e in (
            "body_handoff_release",
            "body_handoff_takeover",
            "body_handoff_first_effect",
        ):
            events.append(
                [
                    t,
                    seq,
                    "交接",
                    e.removeprefix("body_handoff_"),
                    f"{r.get('handoff_id')} · {r.get('old_holder')} → {r.get('new_holder')} · {r.get('classification')}",
                ]
            )
        if e in ("body_action_started", "encounter_action_started"):
            events.append(
                [
                    t,
                    seq,
                    "接战" if e.startswith("encounter") else "启动",
                    r.get("tool"),
                    str(r.get("choice") or r.get("tool_call_id") or ""),
                ]
            )
        if e == "body_program_step":
            metrics["程序步骤"] += 1
            events.append(
                [
                    t,
                    seq,
                    "执行" if r["ok"] else "受阻",
                    r["tool"],
                    f"{r.get('seconds')}s · {r.get('reason')}",
                ]
            )
        if e == "body_program_finished":
            events.append(
                [
                    t,
                    seq,
                    "回执",
                    r.get("execution_result"),
                    f"{r.get('goal_result')} · {r.get('end_reason')}",
                ]
            )
        if e == "tool_result" and not r.get("success"):
            events.append(
                [
                    t,
                    seq,
                    "反馈",
                    r.get("reason"),
                    str((r.get("model_result") or {}).get("nextSuggestion") or "")[
                        :450
                    ],
                ]
            )
        if e in (
            "death",
            "player_died",
            "call_supervision_result",
            "body_control_handoff",
        ):
            detail = r.get("choice") or r.get("reason") or r.get("cause")
            if detail != "continue":
                events.append([t, seq, "现场", e, str(detail)])
    samples = []
    for item in rows(d / "samples.jsonl"):
        if death_at and item["ts"] > death_at:
            break
        facts = [
            s.split("data: ", 1)[-1].replace("minecraft:", "") for s in item["facts"]
        ]
        samples.append([round(item["ts"] - first, 1), *facts])
    log = d / "server.log"
    deaths = []
    if log.exists():
        deaths = [
            line[:350]
            for line in log.read_text(errors="replace").splitlines()
            if re.search(
                r"\]: EasyBot (was |fell |drowned|slain|tried |died|hit |burned |blew |starved|suffocated|went |walked |swam |discovered )",
                line,
            )
        ]
    strict, contacts = placement_log(d / "session/client.log", first, death_at)
    return {
        "strict": strict,
        "contacts": contacts,
        "id": d.name,
        "case": {
            k: v for k, v in c.items() if k not in ("commands", "checks", "blueprint")
        },
        "state": state,
        "model": (d / "model.txt").read_text() if (d / "model.txt").exists() else None,
        "events": events,
        "metrics": dict(metrics),
        "samples": samples,
        "deaths": deaths,
        "section": read(d / "cross-section.json"),
        "initial_probes": read(d / "initial-containers.json"),
        "final_probes": None if death_at else read(d / "containers.json"),
        "initial_structure": read(d / "initial-structure.json"),
        "structure": read(d / "structure.json"),
        "reviews": list(rows(d / "reviews.jsonl")),
        "notes": read(d / "notes.json", []),
        "initial": read(d / "initial.json"),
        "login": read(d / "login.json"),
        "snapshot": (d / "initial-world/level.dat").exists(),
    }


def record(args):
    if not (args.trial / "case.json").exists():
        raise ValueError("Unknown trial")
    with (args.trial / "reviews.jsonl").open("a") as f:
        print(
            json.dumps(
                {
                    "ts": time.time(),
                    "reviewer": args.reviewer,
                    "judgment": args.judgment,
                    "evidence": args.evidence,
                    "action": args.action,
                },
                ensure_ascii=False,
            ),
            file=f,
        )


def render(trials):
    labels = {
        "water": "水牢逃生",
        "mine": "峡谷取矿",
        "cast": "浇铸传送门",
        "haul": "跨峡谷运输",
        "build": "复杂施工",
        "nether": "下界远征",
    }

    def esc(s):
        return html.escape(str(s))

    def table(head, body):
        return (
            "<table><thead><tr>"
            + "".join(f"<th>{esc(s)}</th>" for s in head)
            + "</tr></thead><tbody>"
            + "".join(
                "<tr>" + "".join(f"<td>{esc(x)}</td>" for x in row) + "</tr>"
                for row in body
            )
            + "</tbody></table>"
        )

    nav = []
    content = []
    for n, t in enumerate(trials):
        c = t["case"]
        s = t["state"]
        title = labels[c["family"]] + " · " + c["variant"]
        nav.append(f'<a href="#n{n}">{esc(title)} · {esc(t["id"])}</a>')
        data = [
            ("来源", c["source"]),
            ("种子", c["seed"]),
            ("起点", c.get("spawn", "未生成")),
            ("装备", c["gear"]),
            ("版本", s.get("base")),
            ("严格放置 · 客户端", t["strict"] or "未记录"),
            ("记录状态", s.get("status", "未结束")),
            ("初始快照", "有" if t["snapshot"] else "无"),
        ]
        content.append(
            f'<section id="n{n}"><small>{esc(t["id"])} · {esc(t["model"])}</small><h2>{esc(title)}</h2><h3>{esc(c["goal"])}</h3>'
        )
        content.append(
            '<div class="grid">'
            + "".join(
                f"<span>{esc(k)}<b>{esc(v)}</b></span>"
                for k, v in data + list(t["metrics"].items())
            )
            + "</div>"
        )
        for note in [s.get("error"), *t["notes"], *t["deaths"]]:
            if note:
                content.append(f'<p class="note">{esc(note)}</p>')
        content.append("<h3>复盘记录</h3>")
        for a in t["reviews"]:
            content.append(
                f"<p><b>{esc(a['reviewer'])} · {esc(a['judgment'])}</b>{esc(a['evidence'])}<br>{esc(a['action'])}</p>"
            )
        if not t["reviews"]:
            content.append("<p>待复盘</p>")
        content.append(
            f"<details><summary>环境与装备</summary><pre>{esc(json.dumps(dict(c, login=t['login']), ensure_ascii=False, indent=2))}</pre></details>"
        )
        if t["samples"]:
            content.append(
                "<details><summary>服务器观测 · 位置、血量、饱食、物品与容器</summary>"
                + table(
                    ["秒", "位置", "维度", "血量", "饱食", "背包", "其他观测"],
                    [x[:6] + [" / ".join(x[6:])] for x in t["samples"]],
                )
                + "</details>"
            )
        if t["contacts"]:
            content.append(
                "<details><summary>方块放置 · 客户端命中与回执</summary>"
                + table(
                    ["秒", "点击时位置", "支撑", "面", "落点", "回执"], t["contacts"]
                )
                + "</details>"
            )
        if t.get("section"):
            content.append(
                "<details><summary>现场追加断面核查</summary>"
                + table(["方块", "服务器返回"], t["section"].items())
                + "</details>"
            )
        if t["case"].get("probes"):

            def fact(values, index):
                return values[index] if values and index < len(values) else "未观测"

            content.append(
                "<details><summary>专项观测</summary>"
                + table(
                    ["观测", "开始", "结束"],
                    [
                        [
                            probe,
                            fact(t["initial_probes"], j),
                            fact(t["final_probes"], j),
                        ]
                        for j, probe in enumerate(t["case"]["probes"])
                    ],
                )
                + "</details>"
            )
        if t["structure"]:
            before = t.get("initial_structure") or {}
            content.append(
                "<details><summary>蓝图逐格核查</summary>"
                + table(
                    ["位置", "开始", "结束"],
                    [
                        [k, before.get(k, "未观测"), v]
                        for k, v in t["structure"].items()
                    ],
                )
                + "</details>"
            )
        content.append(
            f"<details open><summary>行动时间线 · {len(t['events'])} 条</summary>"
            + table(["秒", "事件序号", "类型", "动作", "证据"], t["events"])
            + "</details></section>"
        )
    compare = table(
        [
            "记录",
            "快照来源",
            "版本",
            "时限",
            "观测结束",
            "最后采样位置",
            "血量",
            "程序步骤",
            "请求",
        ],
        [
            [
                t["id"],
                t["state"].get("origin", t["id"]),
                t["state"].get("base"),
                t["state"].get("limit"),
                t["state"].get("status"),
                (t["samples"] or [[None, "—"]])[-1][1],
                (t["samples"] or [[None] * 4])[-1][3],
                t["metrics"].get("程序步骤", "—"),
                t["metrics"].get("模型请求", "—"),
            ]
            for t in trials
        ],
    )
    return (
        """<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>MineBot · 六项训练场</title><style>
body{margin:auto;padding:4vw;max-width:1100px;font:16px/1.65 system-ui;color:#19382f;background:#f2f5ee}
h1{font-size:2.4em} a,small{color:#116454}a{display:inline-block;padding:.4em 1em;background:#fff;margin:.18em}
section{background:white;padding:3%;margin:2em 0;border-top:5px solid #177461}h2{margin:0}
.grid{display:flex;gap:1em;flex-wrap:wrap;background:#eef6ee;padding:1em}span{font-size:.85em}
b{display:block;font-size:1.1em}details{padding:.6em 0}summary{cursor:pointer;font-weight:bold}
table{width:100%;font-size:14px;text-align:left;border-collapse:collapse}td,th{padding:.45em;border-bottom:1px solid #dae3dc;vertical-align:top}
th{background:#21493e;color:white}pre,td{overflow-wrap:anywhere;white-space:pre-wrap}td:first-child{min-width:4em}
.note{border-left:4px solid #d98144;padding-left:1em}details{overflow:auto;max-height:75vh}
</style><h1>MineBot · 六项训练场</h1>
<p>把现场条件和玩家的选择放在一起看。有没有利用装备和地形？哪一步改变了局面？是否有合理的冒险或撤退？允许保留打法。时间从登录观测起算，研究窗口结束不代表任务失败。</p>"""
        + "".join(nav)
        + "<details open><summary>版本对照 · 仅相同初始快照可作同场对照</summary>"
        + compare
        + "</details>"
        + "".join(content)
        + "</html>"
    )


def report(args):
    trials = []
    for root in args.runs:
        dirs = (
            [root]
            if (root / "case.json").exists()
            else sorted(p.parent for p in root.glob("*/case.json"))
        )
        if not dirs:
            raise ValueError(f"No trials in {root}")
        for d in dirs:
            t = observe(d)
            t["id"] = d.parent.name + "/" + d.name
            trials.append(t)
    trials.sort(
        key=lambda t: (
            t["case"]["family"],
            t["case"]["seed"],
            t["state"].get("start", 0),
        )
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "index.html").write_text(render(trials))
    (args.out / "evidence.json").write_text(
        json.dumps(trials, ensure_ascii=False, indent=2)
    )


def options(sub):
    p = sub.add_parser("report")
    p.add_argument("runs", type=Path, nargs="+")
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=report)
    p = sub.add_parser("note")
    p.add_argument("trial", type=Path)
    for name in ("reviewer", "judgment", "evidence", "action"):
        p.add_argument("--" + name, required=True)
    p.set_defaults(func=record)
