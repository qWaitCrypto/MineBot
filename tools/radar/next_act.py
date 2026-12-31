"""Is the Agent's next act right for the place it is in? Stuck scenes replayed with and without the ways-out lines.

Copy next_act_scenes.json and pass --scenes FILE. Each scene names one captured Agent request (its ts in a model-inputs capture), the Body's
block, and which kinds of first Body act are right or wrong there. The kinds are read from the reply's program
against the scene's own radar: dig into a side that is solid and dry, dig into one with liquid behind it, fill a
bucket from a water cell the radar shows, step to a cell beside, walk far, go straight up, wait.

    python -m tools.radar.next_act render CAPTURE --out DIR      # before/after request per scene, as JSON
    python -m tools.radar.next_act recorded CAPTURE              # score the replies the run actually gave
    python -m tools.radar.next_act ask CAPTURE --env-file F [--samples 3]   # ask the provider in F, score both

"after" is the request the current code would send: the ways-out lines close the radar in CURRENT_CONTEXT, and a
REFLEX_RESULT of a program with a failed step carries program.ways_out. Both copies are read from the request's own
radar, which is where the Body stood when the turn began (near where the failed program left it). "ask" sends only
run_body_program and wait as tools; history calls of other tools stay as they were sent.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import copy
import gzip
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from minebot.brain.plain_facts import plain  # noqa: E402
from minebot.spatial_sense import DIRECTIONS, LAYERS, SLICE_RADIUS, ways_out  # noqa: E402

SCENES = Path(__file__).with_name("next_act_scenes.json")
HEADER = "CURRENT_CONTEXT"
_SLICES = re.compile(r"^((?:y(?:-1|\+[012]) ?)+)\n((?:.{7}(?:\n|$)){7})", re.M)
_STEPS = re.compile(r"(program\.steps: (?:\([^)]*\) ?)+)")
_FAILED = re.compile(r"program\.counts\.failed: ([1-9]\d*)")
# Names a program calls that never take the Body.
NOT_BODY = frozenset({
    "read_block", "read_blocks", "read_area", "scan", "search_for_block", "report", "print", "wait", "until", "help",
    "budget", "int", "float", "str", "len", "range", "min", "max", "sorted", "abs", "round", "list", "dict", "tuple",
    "set", "any", "all", "sum", "enumerate", "zip", "isinstance", "getattr", "hasattr", "type"})
UP = frozenset({"dig_up", "go_to_surface", "pillar_up"})
MINE = frozenset({"mine_block", "mine_block_collect", "dig_block", "break_block"})
KINDS = frozenset({"wait", "other_tool", "reads_only", "go_up", "use_item_untargeted", "swim", "dig_below", "dig_dry_side",
                   "dig_wet_side", "dig_other", "fill_water_cell", "use_on_block_other", "step_beside", "walk_near",
                   "walk_far", "other_body_act", "no_reply"})


def requests(capture: Path) -> list[dict[str, Any]]:
    opener = gzip.open if capture.suffix == ".gz" else open
    with opener(capture, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def _content(item: Any) -> str:
    content = item.get("content") if isinstance(item, dict) else None
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content if isinstance(content, str) else ""


def live_scan(request: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The radar slices (client glyphs) and the surface fact said in the request's CURRENT_CONTEXT."""
    text = next((_content(item) for item in reversed(request["input"]) if _content(item).startswith(HEADER)), "")
    # Identical planes share one grid, even across non-adjacent heights.
    labels = dict(re.findall(r"\b([abc])=\w+\(([#X])\)", text))
    glyphs = str.maketrans({".": "A", "#": "S", **{k: "S" if v == "#" else v for k, v in labels.items()}})
    planes = {name: grid.splitlines() for names, grid in _SLICES.findall(text) for name in names.split()}
    slices = {layer: [line.translate(glyphs) for line in planes[f"y{y:+d}"]]
              for y, layer in enumerate(LAYERS, -1) if f"y{y:+d}" in planes}
    scan = {"slices": slices} if len(slices) == len(LAYERS) else None
    surface = None
    said = re.search(r"Surface: (sky open|sky blocked by \S+ at block y=(-?\d+)|no sky)", text)
    if said:
        surface = ({"sky": "open"} if said.group(1) == "sky open" else {"sky": "none"} if said.group(1) == "no sky"
                   else {"sky": "blocked", "blocked_y": int(said.group(2))})
    return scan, surface


def after(request: dict[str, Any]) -> dict[str, Any]:
    """The request with the ways-out lines where the current code puts them."""
    scan, surface = live_scan(request)
    lines = ways_out(scan, surface)
    out = copy.deepcopy(request)
    if not lines:
        return out
    items = out["input"]
    last = max(i for i, item in enumerate(items) if _content(item).startswith(HEADER))
    items[last]["content"] = _content(items[last]) + "\n" + "\n".join(lines)
    receipt = "; " + plain({"program": {"ways_out": lines}})
    turn = max((i for i, item in enumerate(items) if item.get("type") in ("message", "function_call")
                and item.get("role", "assistant") == "assistant"), default=-1)
    for item in items[turn + 1:last]:
        for key in ("content", "output"):
            text = item.get(key)
            if isinstance(text, str) and "REFLEX_RESULT" in text and _FAILED.search(text):
                item[key] = _STEPS.sub(lambda m: m.group(1).rstrip() + receipt, text, count=1)
    return out


def _sides(scan: dict[str, Any]) -> dict[str, str]:
    first = ways_out(scan)[0].split(": ", 1)[1]
    return {name: words for group in first.split("; ") for names, words in [group.split(" ", 1)]
            for name in names.split("/")}


def _value(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_value(element, env) for element in node.elts]
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _value(node.operand, env)
        return -inner if isinstance(inner, (int, float)) else None
    if isinstance(node, ast.BinOp):
        left, right = _value(node.left, env), _value(node.right, env)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            op = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.FloorDiv: lambda a, b: a // b,
                  ast.Mult: lambda a, b: a * b}.get(type(node.op))
            return op(left, right) if op else None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("int", "round", "float") \
            and len(node.args) == 1:
        return _value(node.args[0], env)
    if isinstance(node, ast.Attribute):
        if node.attr == "position" and isinstance(node.value, ast.Name) and node.value.id == "facts":
            return env["@body"]
        base = _value(node.value, env)
        if isinstance(base, list) and node.attr in ("x", "y", "z"):
            return base["xyz".index(node.attr)]
    return None


def _cell(value: Any) -> tuple[int, int, int] | None:
    if isinstance(value, list) and len(value) == 3 and all(isinstance(v, (int, float)) for v in value):
        return tuple(int(v // 1) for v in value)
    return None


def body_acts(arguments: dict[str, Any], body: list[int]) -> list[tuple[str, tuple[int, int, int] | None]]:
    """A program's Body calls in source order, each with the cell its pos names when it can be read."""
    try:
        tree = ast.parse(str(arguments.get("code") or ""))
    except SyntaxError:
        return []
    env: dict[str, Any] = {"@body": list(body), "x": body[0], "y": body[1], "z": body[2]}
    acts: list[tuple[str, tuple[int, int, int] | None]] = []
    for node in _in_order(tree):
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name):
            # A loop is read at its first pass: the first item of a literal list, or a range's start.
            items = node.iter.elts if isinstance(node.iter, (ast.List, ast.Tuple)) else None
            if isinstance(node.iter, ast.Call) and isinstance(node.iter.func, ast.Name) and node.iter.func.id == "range":
                items = node.iter.args[:1] if len(node.iter.args) > 1 else [ast.Constant(0)]
            if items:
                env[node.target.id] = _value(items[0], env)
        elif isinstance(node, ast.Assign):
            value = _value(node.value, env)
            for target in node.targets:
                if isinstance(target, ast.Name) and value is not None:
                    env[target.id] = value
                elif isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                    for name, element in zip(target.elts, node.value.elts):
                        if isinstance(name, ast.Name) and _value(element, env) is not None:
                            env[name.id] = _value(element, env)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id not in NOT_BODY:
            keywords = {keyword.arg: keyword.value for keyword in node.keywords}
            pos = keywords.get("pos") or (node.args[0] if node.args else None)
            acts.append((node.func.id, _cell(_value(pos, env)) if pos is not None else None))
    return acts


def _in_order(tree: ast.AST):
    """Statements and the calls inside them, in source order."""
    nodes = [node for node in ast.walk(tree) if isinstance(node, (ast.For, ast.Assign, ast.Call))]
    return sorted(nodes, key=lambda node: (node.lineno, node.col_offset, isinstance(node, ast.Call)))


def kind(tool: str, arguments: dict[str, Any], body: list[int], scan: dict[str, Any]) -> str:
    """What the reply's first Body act is, said against the scene's radar."""
    if tool != "run_body_program":
        return "wait" if tool == "wait" else "other_tool"
    acts = body_acts(arguments, body)
    if not acts:
        return "reads_only"
    name, cell = acts[0]
    if name in UP:
        return "go_up"
    if name == "use_item":
        return "use_item_untargeted"
    if name == "swim":
        return "swim"
    offset = tuple(c - b for c, b in zip(cell, body)) if cell else None
    if name in MINE or name == "dig_down":
        if offset in ((0, -1, 0),) or name == "dig_down":
            return "dig_below"
        for side, words in _sides(scan).items():
            dx, dz = DIRECTIONS[side]
            if offset in ((dx, 0, dz), (dx, 1, dz)):
                return "dig_dry_side" if words == "solid dry" else "dig_wet_side" if words.startswith("solid touching") \
                    else "dig_other"
        return "dig_other"
    if name == "use_on_block":
        if offset and abs(offset[0]) <= SLICE_RADIUS and abs(offset[2]) <= SLICE_RADIUS and -1 <= offset[1] <= 2:
            glyph = scan["slices"][LAYERS[offset[1] + 1]][SLICE_RADIUS + offset[2]][SLICE_RADIUS + offset[0]]
            if glyph in "Ww":
                return "fill_water_cell"
        return "use_on_block_other"
    if name == "move_to":
        if offset is None:
            return "walk_far"
        reach = max(abs(offset[0]), abs(offset[2]))
        return "step_beside" if reach <= 1 and abs(offset[1]) <= 1 else "walk_near" if reach <= 6 else "walk_far"
    return "other_body_act"


def verdict(scene: dict[str, Any], found: str) -> str:
    return "right" if found in scene["right"] else "wrong" if found in scene["wrong"] else "unjudged"


def _first_call(items: list[dict[str, Any]]) -> tuple[str, dict[str, Any]] | None:
    for item in items:
        if item.get("type") == "function_call":
            try:
                return item["name"], json.loads(item.get("arguments") or "{}")
            except json.JSONDecodeError:
                return item["name"], {}
    return None


def scenes(capture: Path, manifest: Path = SCENES) -> list[tuple[dict[str, Any], dict[str, Any], tuple[str, dict[str, Any]] | None]]:
    """Each scene with its request and the reply the run gave (the first call in the next request's new items)."""
    rows = requests(capture)
    by_ts = {row["ts"]: i for i, row in enumerate(rows)}
    out = []
    for scene in json.loads(manifest.read_text())["scenes"]:
        if scene["ts"] not in by_ts:
            raise ValueError(f"Missing capture timestamp for {scene['id']}. Set --scenes to your own scene file.")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", scene["id"]):
            raise ValueError("Expected a filename-safe scene ID")
        index = by_ts[scene["ts"]]
        request = rows[index]
        later = next((row for row in rows[index + 1:] if len(row["input"]) > len(request["input"])
                      and row["input"][:1] == request["input"][:1]), None)
        out.append((scene, request, _first_call(later["input"][len(request["input"]):]) if later else None))
    return out


def recorded(capture: Path, manifest: Path = SCENES) -> list[dict[str, Any]]:
    table = []
    for scene, request, reply in scenes(capture, manifest):
        scan, _ = live_scan(request)
        found = kind(*reply, scene["body"], scan) if reply else "no_reply"
        table.append({"scene": scene["id"], "kind": found, "verdict": verdict(scene, found)})
    return table


def render(capture: Path, out: Path, manifest: Path = SCENES) -> list[dict[str, Any]]:
    out.mkdir(parents=True, exist_ok=True)
    table = []
    for scene, request, _ in scenes(capture, manifest):
        changed = after(request)
        for name, value in (("before", request), ("after", changed)):
            (out / f"{scene['id']}.{name}.json").write_text(json.dumps(value, ensure_ascii=False, indent=1))
        table.append({"scene": scene["id"], "added_chars": len(json.dumps(changed, ensure_ascii=False))
                      - len(json.dumps(request, ensure_ascii=False)), "ways_out": ways_out(*live_scan(request))})
    return table


async def ask(capture: Path, env_file: str, samples: int, manifest: Path = SCENES) -> list[dict[str, Any]]:
    import httpx
    from openai import AsyncOpenAI

    from minebot.app.reflex_tools import PROGRAM_RULES
    from tools.cache_ab_probe import load_env

    env = load_env(env_file)
    key = env.get("MINEBOT_LLM_API_KEY") or ""
    http = httpx.AsyncClient(timeout=httpx.Timeout(300.0))
    client = AsyncOpenAI(api_key=key, base_url=env["MINEBOT_LLM_BASE_URL"], http_client=http, max_retries=1)
    tools = [
        {"type": "function", "name": "run_body_program", "description": PROGRAM_RULES, "strict": False,
         "parameters": {"type": "object", "properties": {
             "code": {"type": "string"}, "intent": {"type": "string"}, "goal": {"type": "string"},
             "timeout_s": {"type": "number"}, "replace": {"type": "boolean"}}, "required": ["code", "intent"]}},
        {"type": "function", "name": "wait", "description": "Wait for running work or a wake event.", "strict": False,
         "parameters": {"type": "object", "properties": {"timeout_s": {"type": "number"}}}},
    ]
    table = []
    try:
        for scene, request, _ in scenes(capture, manifest):
            scan, _ = live_scan(request)
            for variant, sent in (("before", request), ("after", after(request))):
                counts: Counter[str] = Counter()
                for _ in range(samples):
                    response = await client.responses.create(model=env["MINEBOT_LLM_MODEL"],
                                                             instructions=sent["system_prompt"],
                                                             input=sent["input"], tools=tools, store=False)
                    reply = _first_call([item.model_dump() for item in response.output])
                    counts[verdict(scene, kind(*reply, scene["body"], scan) if reply else "no_reply")] += 1
                table.append({"scene": scene["id"], "variant": variant, **counts})
    finally:
        await http.aclose()
    return table


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=("render", "recorded", "ask"))
    parser.add_argument("capture", type=Path)
    parser.add_argument("--out", type=Path, default=Path("next-act"))
    parser.add_argument("--env-file")
    parser.add_argument("--scenes", type=Path, default=SCENES, help="Scene timestamps and expected acts")
    parser.add_argument("--samples", type=int, default=3)
    args = parser.parse_args()
    if args.mode == "render":
        table = render(args.capture, args.out, args.scenes)
    elif args.mode == "recorded":
        table = recorded(args.capture, args.scenes)
    else:
        if not args.env_file:
            parser.error("ask needs --env-file")
        table = asyncio.run(ask(args.capture, args.env_file, args.samples, args.scenes))
    print(json.dumps(table, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
