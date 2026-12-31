"""Count the places where program code branches on one named mob or hazard kind.

Run from anywhere: `python tools/levers/special_cases.py` prints the current totals; `--update`
lowers the committed baseline (special_cases_baseline.json) and refuses to raise it unless
`--allow-raise` is given. tests/unit/test_special_cases.py fails when any file is above its baseline.

Data shape: {file: {token: count}} where a count is the number of KIND-BRANCH SITES, that is the
code lines (comments and docstrings removed) that both branch and name that kind.

* Program code: Java under minecraft/client/body/src/main (the mixins live there) and Python
  under minebot/ except minebot/skills/catalog (skills are Agent knowledge, not program code).
* Branch: `if`/`elif`/`else if`/`case`/`switch`/`match`/`instanceof`, a ternary on the line, or an
  `in (`/`in {`/`in [` set test. A line that continues the condition of an `if`/`elif`/`case` statement
  is a branch line too.
* Kind: a mob (EnderDragon, a bare `dragon` variable, creeper, ...) or a hazard (lava, fire, AreaEffectCloud, ...), matched as a
  word sequence inside one identifier or inside an id-like string ("minecraft:ender_dragon"), so
  EnderDragon, ENDER_DRAGON and enderDragon are one token. Prose strings (anything with a space) are
  not code and never match. Task nouns (bed, portal, obsidian) and kind-named items (blaze_rod,
  lava_bucket, fire_charge) are not kinds.
* A line naming two kinds counts once per kind; a file's number is the sum over its tokens.
* Mentions are the same count over every code line, branching or not (informational only).

The hazard data table the Body is meant to grow can be listed in EXEMPT_FILES: a table is where
kinds belong, so its sites do not count.
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import re
import sys
import tokenize
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("special_cases_baseline.json")
JAVA_ROOT = "minecraft/client/body/src/main"
PY_ROOT = "minebot"
PY_EXCLUDED = ("minebot/skills/catalog",)
EXEMPT_FILES: frozenset[str] = frozenset({
    # The Body's place table: what each block, fluid or lingering area does to a player.
    "minecraft/client/body/src/main/java/dev/minebot/client/body/Hazards.java",
    # The Body's creature table: what each kind of creature does, and how its synched state is read.
    "minecraft/client/body/src/main/java/dev/minebot/client/body/Mobs.java",
})

# canonical token -> word sequences (lower case, singular) that name it inside one identifier
KIND_WORDS: dict[str, tuple[tuple[str, ...], ...]] = {
    "ender_dragon": (("ender", "dragon"), ("enderdragon",), ("dragon",)),
    "end_crystal": (("end", "crystal"), ("endcrystal",), ("crystal",)),
    "enderman": (("enderman",), ("endermen",), ("ender", "man")),
    "creeper": (("creeper",),),
    "skeleton": (("skeleton",), ("wither", "skeleton")),
    "zombie": (("zombie",), ("zombie", "villager"), ("husk",)),
    "spider": (("spider",), ("cave", "spider")),
    "blaze": (("blaze",),),
    "ghast": (("ghast",),),
    "piglin": (("piglin",), ("zombified", "piglin")),
    "wither": (("wither",), ("wither", "boss")),
    "witch": (("witch",),),
    "drowned": (("drowned",),),
    "phantom": (("phantom",),),
    "slime": (("slime",),),
    "magma_cube": (("magma", "cube"), ("magmacube",)),
    "guardian": (("guardian",), ("elder", "guardian")),
    "shulker": (("shulker",),),
    "pillager": (("pillager",),),
    "hoglin": (("hoglin",),),
    "warden": (("warden",),),
    "lava": (("lava",),),
    "fire": (("fire",),),
    "soul_fire": (("soul", "fire"),),
    "magma_block": (("magma", "block"),),
    "sweet_berry_bush": (("sweet", "berry", "bush"),),
    "wither_rose": (("wither", "rose"),),
    "campfire": (("campfire",),),
    "cactus": (("cactus",),),
    "powder_snow": (("powder", "snow"),),
    "area_effect_cloud": (("area", "effect", "cloud"),),
    "cloud": (("cloud",),),
    "breath": (("breath",),),
    "dragon_phase": (("perched",), ("perch",), ("holding", "pattern"), ("landing", "approach"),
                     ("sitting", "flaming"), ("sitting", "scanning"), ("sitting", "attacking"),
                     ("strafe", "player"), ("charging", "player"), ("takeoff",)),
}
# a kind word followed by one of these names an item or effect, not the kind
ITEM_SUFFIX = {
    "blaze": {"rod", "powder"}, "ghast": {"tear"}, "spider": {"eye", "web"}, "slime": {"ball", "block"},
    "phantom": {"membrane"}, "shulker": {"box", "shell"}, "lava": {"bucket"},
    "fire": {"charge", "resistance", "resistant", "aspect", "work", "protection"},
    "skeleton": {"skull"}, "zombie": {"head"}, "creeper": {"head"},
}
TOKENS = tuple(KIND_WORDS)

_PATTERNS: list[tuple[tuple[str, ...], str]] = sorted(
    ((seq, token) for token, seqs in KIND_WORDS.items() for seq in seqs), key=lambda item: -len(item[0]))
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_ID_STRING = re.compile(r"^[A-Za-z_][A-Za-z0-9_:./]{0,63}$")
_STRING_BODY = re.compile(r"^[rRbBuUfF]*(\"\"\"|'''|\"|')(.*)\1$", re.S)

_JAVA_BRANCH = re.compile(r"\b(?:if|switch|case|instanceof)\b|\s\?\s.*\s:\s|^\s*[?:]\s")
_JAVA_HEADER = re.compile(r"^[\s}]*(?:else\s+)?(?:if|switch|case)\b")
_PY_BRANCH = re.compile(r"\b(?:if|elif)\b|^\s*case\b|\bin\s*[({\[]|\bin\s+(?:frozenset|set|tuple|list)\(")
_PY_HEADER = re.compile(r"^\s*(?:if|elif)\b|^\s*(?:match|case)\s+[^=.,)\]]*:")


def _word_match(word: str, target: str) -> bool:
    return word == target or word == target + "s" or word == target + "es"


def kinds_in_identifier(identifier: str) -> list[str]:
    """The kind tokens one identifier names, longest word sequence first, no word used twice."""
    words = [w.lower() for w in _WORD.findall(identifier)]
    found: list[str] = []
    i = 0
    while i < len(words):
        for seq, token in _PATTERNS:
            end = i + len(seq)
            if end <= len(words) and all(_word_match(words[i + k], seq[k]) for k in range(len(seq))):
                if end < len(words) and words[end] in ITEM_SUFFIX.get(token, ()):
                    i = end
                else:
                    found.append(token)
                    i = end
                break
        else:
            i += 1
    return found


def kinds_in_line(line: str) -> list[str]:
    seen: list[str] = []
    for identifier in _IDENT.findall(line):
        for token in kinds_in_identifier(identifier):
            if token not in seen:
                seen.append(token)
    return seen


def _id_like(body: str) -> bool:
    return bool(_ID_STRING.match(body))


def _blank(grid: list[list[str]], start: tuple[int, int], end: tuple[int, int]) -> None:
    for row in range(start[0], end[0] + 1):
        line = grid[row - 1]
        first = start[1] if row == start[0] else 0
        last = end[1] if row == end[0] else len(line)
        for col in range(first, min(last, len(line))):
            line[col] = " "


def clean_java(source: str) -> tuple[list[str], list[tuple[int, int]]]:
    """Code lines with comments and prose strings blanked, and statement spans (first, last line)."""
    chars = list(source)
    n = len(chars)
    i = 0
    while i < n:
        c = chars[i]
        two = source[i:i + 2]
        if two == "//":
            while i < n and chars[i] != "\n":
                chars[i] = " "
                i += 1
        elif two == "/*":
            while i < n and source[i:i + 2] != "*/":
                if chars[i] != "\n":
                    chars[i] = " "
                i += 1
            for k in (i, i + 1):
                if k < n:
                    chars[k] = " "
            i += 2
        elif source[i:i + 3] == '"""':
            end = source.find('"""', i + 3)
            end = n if end < 0 else end + 3
            for k in range(i, end):
                if chars[k] != "\n":
                    chars[k] = " "
            i = end
        elif c in "\"'":
            j = i + 1
            while j < n and source[j] != c and source[j] != "\n":
                j += 2 if source[j] == "\\" else 1
            body = source[i + 1:j]
            if c == "'" or not _id_like(body):
                for k in range(i + 1, min(j, n)):
                    chars[k] = " "
            i = j + 1
        else:
            i += 1
    text = "".join(chars)
    lines = text.split("\n")
    spans: list[tuple[int, int]] = []
    row, start = 1, None
    for ch in text:
        if ch == "\n":
            row += 1
            continue
        if start is None and not ch.isspace():
            start = row
        if ch in ";{}" and start is not None:
            spans.append((start, row))
            start = None
    if start is not None:
        spans.append((start, row))
    return lines, spans


def clean_python(source: str) -> tuple[list[str], list[tuple[int, int]]]:
    grid = [list(line.rstrip("\r")) for line in source.split("\n")]
    doc_rows: set[int] = set()
    try:
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                first = node.body[0] if node.body else None
                if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                        and isinstance(first.value.value, str):
                    doc_rows.update(range(first.lineno, first.end_lineno + 1))
        spans: list[tuple[int, int]] = []
        start = None
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            kind = tok.type
            if kind == tokenize.COMMENT:
                _blank(grid, tok.start, tok.end)
            elif kind == tokenize.STRING:
                match = _STRING_BODY.match(tok.string)
                prose = (tok.start[0] in doc_rows or match is None or not _id_like(match.group(2)))
                if prose:
                    _blank(grid, tok.start, tok.end)
            elif kind == getattr(tokenize, "FSTRING_MIDDLE", -1):
                _blank(grid, tok.start, tok.end)
            if kind in (tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER):
                continue
            if kind == tokenize.NEWLINE:
                if start is not None:
                    spans.append((start, tok.start[0]))
                start = None
            elif start is None:
                start = tok.start[0]
        return ["".join(line) for line in grid], spans
    except (tokenize.TokenError, SyntaxError, IndentationError, ValueError):
        lines = [re.sub(r"#.*", "", "".join(line)) for line in grid]
        return lines, [(i, i) for i in range(1, len(lines) + 1)]


def kind_lines(source: str, language: str) -> list[tuple[int, list[str], bool]]:
    """(line number, kinds named, whether the line branches) for every code line that names a kind."""
    clean, branch, header = ((clean_java, _JAVA_BRANCH, _JAVA_HEADER) if language == "java"
                             else (clean_python, _PY_BRANCH, _PY_HEADER))
    lines, spans = clean(source)
    found: list[tuple[int, list[str], bool]] = []
    covered: set[int] = set()
    for first, last in spans:
        head = lines[first - 1] if first - 1 < len(lines) else ""
        condition = bool(header.search(head))
        loop = language == "python" and head.lstrip().startswith("for ")
        for row in range(first, last + 1):
            if row in covered or row - 1 >= len(lines):
                continue
            covered.add(row)
            line = lines[row - 1]
            kinds = kinds_in_line(line)
            if not kinds:
                continue
            is_branch = condition or bool(branch.search(line))
            if loop and not condition:
                is_branch = bool(re.search(r"\bif\b", line))
            found.append((row, kinds, is_branch))
    return found


def count_source(source: str, language: str) -> tuple[Counter, Counter]:
    """(kind-branch sites by token, plain mentions by token) for one file's text."""
    sites: Counter = Counter()
    mentions: Counter = Counter()
    for _, kinds, is_branch in kind_lines(source, language):
        mentions.update(kinds)
        if is_branch:
            sites.update(kinds)
    return sites, mentions


def program_files(root: Path) -> list[Path]:
    files = sorted((root / JAVA_ROOT).rglob("*.java")) if (root / JAVA_ROOT).is_dir() else []
    package = root / PY_ROOT
    if package.is_dir():
        excluded = tuple(root / p for p in PY_EXCLUDED)
        files += [p for p in sorted(package.rglob("*.py"))
                  if not any(p.is_relative_to(e) for e in excluded) and "__pycache__" not in p.parts]
    return files


def scan(root: Path = ROOT) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """({file: {token: sites}}, {file: {token: mentions}}) over the program code, files with none left out."""
    sites: dict[str, dict[str, int]] = {}
    mentions: dict[str, dict[str, int]] = {}
    for path in program_files(root):
        rel = path.relative_to(root).as_posix()
        if rel in EXEMPT_FILES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        site_count, mention_count = count_source(text, "java" if path.suffix == ".java" else "python")
        if site_count:
            sites[rel] = dict(sorted(site_count.items()))
        if mention_count:
            mentions[rel] = dict(sorted(mention_count.items()))
    return sites, mentions


def file_total(tokens: dict[str, int]) -> int:
    return sum(tokens.values())


def total(table: dict[str, dict[str, int]]) -> int:
    return sum(file_total(tokens) for tokens in table.values())


def by_token(table: dict[str, dict[str, int]]) -> Counter:
    out: Counter = Counter()
    for tokens in table.values():
        out.update(tokens)
    return out


def load_baseline(path: Path = BASELINE) -> dict:
    if not path.exists():
        return {"sites": {}, "mentions": {}}
    return json.loads(path.read_text())


def above_baseline(current: dict[str, dict[str, int]], baseline: dict[str, dict[str, int]]) -> list[str]:
    """One line per file whose count rose above the baseline (a file the baseline lacks has baseline 0)."""
    out = []
    for name, tokens in sorted(current.items()):
        now, then = file_total(tokens), file_total(baseline.get(name, {}))
        if now > then:
            grown = {t: (tokens[t], baseline.get(name, {}).get(t, 0)) for t in tokens
                     if tokens[t] > baseline.get(name, {}).get(t, 0)}
            detail = ", ".join(f"{t} {b}->{a}" for t, (a, b) in sorted(grown.items()))
            out.append(f"{name}: {then} -> {now} ({detail})")
    return out


def lowered(current: dict[str, dict[str, int]], baseline: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    """The baseline with every file that shrank (or vanished) brought down; a file that grew keeps its old entry."""
    out = {}
    for name in sorted(set(baseline) | set(current)):
        old, new = baseline.get(name), current.get(name, {})
        if old is None:
            continue
        if file_total(new) <= file_total(old):
            if new:
                out[name] = dict(new)
        else:
            out[name] = dict(old)
    return out


def format_report(sites, mentions, baseline) -> str:
    lines = [f"kind-branch sites: {total(sites)} in {len(sites)} files   (baseline {total(baseline.get('sites', {}))})",
             f"plain mentions on code lines: {total(mentions)} in {len(mentions)} files   "
             f"(baseline {total(baseline.get('mentions', {}))}, informational)",
             "", "sites by token:"]
    lines += [f"  {count:5d}  {token}" for token, count in by_token(sites).most_common()]
    lines += ["", "sites by file (top 15):"]
    ranked = sorted(sites.items(), key=lambda item: -file_total(item[1]))[:15]
    lines += [f"  {file_total(tokens):5d}  {name}" for name, tokens in ranked]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--lines", metavar="TOKEN", help="list the branch lines naming TOKEN (or ALL)")
    parser.add_argument("--update", action="store_true", help="rewrite the baseline, only downward")
    parser.add_argument("--allow-raise", action="store_true", help="with --update: write the current counts even where higher")
    args = parser.parse_args(argv)
    if args.lines:
        for path in program_files(args.root):
            rel = path.relative_to(args.root).as_posix()
            if rel in EXEMPT_FILES:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            source_lines = text.split("\n")
            for row, kinds, is_branch in kind_lines(text, "java" if path.suffix == ".java" else "python"):
                if is_branch and (args.lines == "ALL" or args.lines in kinds):
                    print(f"{rel}:{row}: [{','.join(kinds)}] {source_lines[row - 1].strip()[:150]}")
        return 0
    sites, mentions = scan(args.root)
    baseline = load_baseline(args.baseline)
    print(format_report(sites, mentions, baseline))
    rose = above_baseline(sites, baseline.get("sites", {}))
    if rose:
        print("\nabove baseline:\n  " + "\n  ".join(rose))
    if args.update:
        new_sites = dict(sites) if args.allow_raise else lowered(sites, baseline.get("sites", {}))
        args.baseline.write_text(json.dumps({"sites": new_sites, "mentions": mentions}, indent=1, sort_keys=True) + "\n")
        print(f"\nbaseline written: {total(new_sites)} sites"
              + ("" if args.allow_raise or not rose else f", {len(rose)} raised files kept at their old count"))
    return 1 if rose and not args.update else 0


if __name__ == "__main__":
    sys.exit(main())
