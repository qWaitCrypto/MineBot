"""Count the places that judge harm (how close is dangerous, how far is safe) outside the single source.

Run from anywhere: `python tools/levers/private_judgments.py` prints the totals; `--sites` lists every site with
its file:line, class and status; `--update` lowers the committed baseline (private_judgments_baseline.json) and
refuses to raise it unless `--allow-raise` is given. tests/unit/test_private_judgments.py fails when a harm site
appears that is neither in the allow list nor in the baseline, or when the harm count rises.

A fact model keeps one source for "who can hurt the Body, from how far, how soon, for how much": the exposure
query and the mechanics table. Every other number that answers that question is a private copy. Three kinds of
site are found:

* a  numeric constant (module, class, local, parameter default; Java static final or ALL_CAPS) whose name speaks
     of danger: danger, safe, threat, hostile, near, radius, reach, distance, lethal, blast, close, away, flee,
     escape, keep, room, fight, strike, swell, fuse.
* b  comparison of a distance, reach or range (dist, distance, away, reach, range, radius, distanceTo,
     distanceToSqr, ...) against a number or an ALL_CAPS constant.
* c  table of numbers keyed by mob kind: a dict or Map keyed by mob names with numeric values, a switch or
     ternary that answers a number per mob kind, a constant named after a mob kind with a numeric value.

Each site is harm (counted) unless its stable key is listed in private_judgments_allow.txt with a reason: an
interaction reach, a search or scan radius, a timeout. Keys carry no line numbers, so a moved line stays
the same site. Python is read by AST, Java by regex over comment-free text.

Allowed homes, never scanned: minebot/contract/exposure.py, Java Exposure*.java, Mobs.java, Hazards.java.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.levers import special_cases as sc  # noqa: E402
BASELINE = Path(__file__).with_name("private_judgments_baseline.json")
ALLOW = Path(__file__).with_name("private_judgments_allow.txt")
JAVA_ROOT = sc.JAVA_ROOT + "/java"
PY_ROOT = sc.PY_ROOT
HOMES = ("minebot/contract/exposure.py",)
HOME_JAVA_NAMES = ("Mobs.java", "Hazards.java")
HOME_JAVA_PREFIX = "Exposure"

DANGER_STEMS = ("danger", "safe", "threat", "hostile", "near", "radius", "reach", "dist", "lethal", "blast",
                "close", "away", "flee", "escape", "keep", "room", "fight", "strike", "swell", "fuse", "pace")
# calls that carry a danger distance as an argument: kiteFrom(..., 7.5), move_away(min_distance=6)
CALL_STEMS = ("kite", "flee", "away", "dodge", "avoid", "retreat", "escape", "blast", "swell", "fuse", "hurts",
              "danger", "threat", "lethal", "strike", "fight", "hostile")
DISTANCE_STEMS = ("dist", "away", "reach", "range", "radius")
# mob kinds only: the hazard tokens (lava, fire, cloud ...) are places, not creatures
MOB_TOKENS = frozenset(sc.KIND_WORDS) - {"lava", "fire", "soul_fire", "magma_block", "sweet_berry_bush", "wither_rose",
                                         "campfire", "cactus", "powder_snow", "area_effect_cloud", "cloud", "breath"}

_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_NUM = r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?[fFdDlL]?"
_JAVA_NUMERIC = re.compile(rf"^\(?\s*{_NUM}(?:\s*[-+*/]\s*\(?\s*{_NUM}\s*\)?)*\s*\)?$")
_JAVA_CONST_OPERAND = rf"(?:{_NUM}|[A-Z][A-Z0-9_]*(?:\.[A-Z][A-Z0-9_]*)*)"
_JAVA_CONST_EXPR = rf"{_JAVA_CONST_OPERAND}(?:\s*[-+*/]\s*{_JAVA_CONST_OPERAND})*"
_JAVA_DISTANCE = (r"(?:\b\w*(?:dist|Dist|DIST|away|Away|AWAY|reach|Reach|REACH|range|Range|RANGE|radius|Radius|RADIUS)\w*|\b\w*[a-z]At\b(?!\s*\())"
                  r"(?:\((?:[^()]|\([^()]*\))*\))?")
def _java_tiny(text: str) -> bool:
    try:
        return abs(float(re.sub(r"[fFdDlL]$", "", text.strip()))) < 0.05
    except ValueError:
        return False


_JAVA_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(((?:[^()]|\([^()]*\))*)\)")
_JAVA_LITERAL = re.compile(r"(?<![\w.\[])-?\d+(?:\.\d+)?[fFdD]?(?![\w.\]])")
_JAVA_INFLATE = re.compile(rf"\binflate\s*\(\s*({_NUM})")
_JAVA_ARITHMETIC = re.compile(rf"\(\s*({_NUM})\s*[-+]\s*(\w*(?:dist|Dist|away|Away)\w*|\w*At|at)\s*\)")
_JAVA_CMP_LEFT = re.compile(rf"({_JAVA_DISTANCE})\s*(<=|>=|<|>|==|!=)\s*({_JAVA_CONST_EXPR})\b")
_JAVA_CMP_RIGHT = re.compile(rf"\b({_JAVA_CONST_EXPR})\s*(<=|>=|<|>|==|!=)\s*({_JAVA_DISTANCE})")
_JAVA_DECL = re.compile(r"(?P<mods>(?:(?:public|private|protected|static|final|volatile|transient)\s+)*)"
                        r"(?:int|long|float|double|short)\s+(?P<name>[A-Za-z_]\w*)\s*=\s*(?P<value>[^;]+);")
_JAVA_METHOD = re.compile(r"^\s*(?:(?:public|private|protected|static|final|synchronized|abstract)\s+)*"
                          r"[A-Za-z_$][\w<>\[\], ?.]*\s+(\w+)\s*\([^;{}]*\)\s*(?:throws [\w, .]+)?\s*\{")
_JAVA_NOT_METHOD = {"if", "for", "while", "switch", "catch", "return", "new", "else", "synchronized", "try", "do"}
_JAVA_CASE_NUMBER = re.compile(rf"\bcase\b[^;:{{}}]*?(?:->|:)\s*(?:return\s+)?\(?\s*{_NUM}\b")
_JAVA_TERNARY_NUMBER = re.compile(rf"\?\s*\(?\s*{_NUM}\s*\)?\s*:\s*\(?\s*{_NUM}")
_JAVA_MAP_NUMBER = re.compile(rf"(?:Map\.entry|Map\.of|\.put|\.putIfAbsent)\s*\([^;]*\b{_NUM}\b")


def words(identifier: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(identifier)]


def call_name(identifier: str) -> bool:
    parts = words(identifier)
    return any(w.startswith(stem) for w in parts for stem in CALL_STEMS) or "run from" in " ".join(parts)


def danger_name(identifier: str) -> bool:
    return any(w.startswith(stem) for w in words(identifier) for stem in DANGER_STEMS)


def mob_named(identifier: str) -> bool:
    return any(token in MOB_TOKENS for token in sc.kinds_in_identifier(identifier))


def is_home(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return rel in HOMES or (rel.endswith(".java") and (name in HOME_JAVA_NAMES or name.startswith(HOME_JAVA_PREFIX)))


class Site:
    __slots__ = ("path", "line", "cls", "key", "text")

    def __init__(self, path: str, line: int, cls: str, ident: str, text: str):
        self.path, self.line, self.cls, self.text = path, line, cls, " ".join(text.split())[:140]
        self.key = f"{path}::{cls}::{ident}"

    def __repr__(self) -> str:
        return f"{self.path}:{self.line}: [{self.cls}] {self.text}"


# ---- Python --------------------------------------------------------------------------------------------------

def _numeric(node: ast.AST | None) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        return _numeric(node.operand)
    if isinstance(node, ast.BinOp):
        return _numeric(node.left) and _numeric(node.right)
    if isinstance(node, (ast.Tuple, ast.List)):
        return bool(node.elts) and all(_numeric(e) for e in node.elts)
    return False


def _numbers_in(node: ast.AST | None) -> bool:
    if _numeric(node):
        return True
    if isinstance(node, (ast.Tuple, ast.List)):
        return any(_numbers_in(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return any(_numbers_in(v) for v in node.values)
    return False


def _last_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _last_name(node.func)
    if isinstance(node, ast.Subscript):
        key = node.slice
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return key.value
        return _last_name(node.value)
    if isinstance(node, ast.BinOp):
        return _last_name(node.left) or _last_name(node.right)
    if isinstance(node, ast.UnaryOp):
        return _last_name(node.operand)
    return ""


def _distance_side(node: ast.AST) -> bool:
    name = _last_name(node)
    return bool(name) and any(w.startswith(stem) for w in words(name) for stem in DISTANCE_STEMS)


def _tiny(node: ast.AST) -> bool:
    """A sign test or an epsilon (below 0.05), not a distance."""
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False
    return isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < 0.05


def _constant_side(node: ast.AST) -> bool:
    if _numeric(node):
        return not _tiny(node)
    if isinstance(node, ast.Name):
        return node.id.isupper() and len(node.id) > 1
    if isinstance(node, ast.Attribute):
        return node.attr.isupper() and len(node.attr) > 1
    if isinstance(node, ast.BinOp):
        return _constant_side(node.left) and _constant_side(node.right)
    return False


class _PyVisitor(ast.NodeVisitor):
    def __init__(self, rel: str, source: str):
        self.rel, self.source, self.sites = rel, source, []
        self.scope: list[str] = []
        self.in_function = 0

    def _add(self, node: ast.AST, cls: str, ident: str) -> None:
        text = self.source.split("\n")[node.lineno - 1]
        where = ".".join(self.scope)
        self.sites.append(Site(self.rel, node.lineno, cls, f"{where}:{ident}" if where else ident, text))

    def _constant(self, node: ast.AST, name: str, value: ast.AST | None) -> None:
        if not _numeric(value):
            return
        lower_local = self.in_function and not name.isupper()
        if lower_local and isinstance(value, ast.Constant) and value.value in (0, 1, -1):
            return
        if danger_name(name):
            self._add(node, "a", name)
        elif mob_named(name):
            self._add(node, "c", name)

    def visit_ClassDef(self, node):
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_FunctionDef(self, node):
        args = node.args
        pairs = list(zip(args.args[len(args.args) - len(args.defaults):], args.defaults))
        pairs += [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
        self.scope.append(node.name)
        self.in_function += 1
        for arg, default in pairs:
            self._constant(default, arg.arg, default)
        self.generic_visit(node)
        self.in_function -= 1
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, (ast.Name, ast.Attribute)):
                self._constant(node, _last_name(target), node.value)
        if isinstance(node.value, ast.Dict):
            name = _last_name(node.targets[0]) if node.targets else ""
            self._table(node.value, name)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        if node.value is not None and isinstance(node.target, (ast.Name, ast.Attribute)):
            self._constant(node, _last_name(node.target), node.value)
        if isinstance(node.value, ast.Dict):
            self._table(node.value, _last_name(node.target))
        self.generic_visit(node)

    def visit_Compare(self, node):
        operands = [node.left, *node.comparators]
        for left, right in zip(operands, operands[1:]):
            for a, b in ((left, right), (right, left)):
                if _distance_side(a) and _constant_side(b):
                    self._add(node, "b", f"{_last_name(a)} vs {ast.unparse(b)}")
                    self.generic_visit(node)
                    return
        self.generic_visit(node)

    def visit_Call(self, node):
        name = _last_name(node.func)
        if name and call_name(name):
            args = [*node.args, *(k.value for k in node.keywords)]
            if any(_numeric(a) and not _tiny(a) for a in args):
                self._add(node, "b", f"call {name}")
        self.generic_visit(node)

    def visit_Dict(self, node):
        if not getattr(node, "_seen", False):
            self._table(node, "")
        self.generic_visit(node)

    def _table(self, node: ast.Dict, name: str) -> None:
        node._seen = True
        keyed = [k for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)
                 and mob_named(k.value)]
        keyed += [k for k in node.keys if isinstance(k, ast.Name) and mob_named(k.id)]
        if not keyed:
            return
        values = [v for k, v in zip(node.keys, node.values) if k in keyed]
        if any(_numbers_in(v) for v in values):
            self._add(node, "c", name or "dict")


def scan_python(source: str, rel: str) -> list[Site]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    visitor = _PyVisitor(rel, source)
    visitor.visit(tree)
    return visitor.sites


# ---- Java ----------------------------------------------------------------------------------------------------

def scan_java(source: str, rel: str) -> list[Site]:
    lines, _ = sc.clean_java(source)
    raw = source.split("\n")
    sites: list[Site] = []
    method = ""
    for index, line in enumerate(lines, start=1):
        head = _JAVA_METHOD.match(line)
        if head and head.group(1) not in _JAVA_NOT_METHOD:
            method = head.group(1)
        where = f"{method}:" if method else ""
        text = raw[index - 1]
        decl = _JAVA_DECL.search(line)
        if decl and _JAVA_NUMERIC.match(decl.group("value").strip()):
            name, mods = decl.group("name"), decl.group("mods")
            if "final" in mods or name.isupper():
                if danger_name(name):
                    sites.append(Site(rel, index, "a", name, text))
                elif mob_named(name):
                    sites.append(Site(rel, index, "c", name, text))
        for pattern in (_JAVA_CMP_LEFT, _JAVA_CMP_RIGHT):
            for match in pattern.finditer(line):
                a, b = (match.group(1), match.group(3)) if pattern is _JAVA_CMP_LEFT else (match.group(3), match.group(1))
                if _java_tiny(b):
                    continue
                sites.append(Site(rel, index, "b", f"{where}{re.sub(r'[(][^)]*[)]', '()', a)} vs {b}", text))
        for match in _JAVA_ARITHMETIC.finditer(line):
            if not _java_tiny(match.group(1)):
                sites.append(Site(rel, index, "b", f"{where}{match.group(2)} against {match.group(1)}", text))
        for match in _JAVA_INFLATE.finditer(line):
            if not _java_tiny(match.group(1)):
                sites.append(Site(rel, index, "b", f"{where}inflate {match.group(1)}", text))
        for call in _JAVA_CALL.finditer(line):
            name = call.group(1)
            if name not in _JAVA_NOT_METHOD and call_name(name):
                if any(not _java_tiny(n) for n in _JAVA_LITERAL.findall(call.group(2))):
                    sites.append(Site(rel, index, "b", f"{where}call {name}", text))
        if sc.kinds_in_line(line) and any(t in MOB_TOKENS for t in sc.kinds_in_line(line)):
            if _JAVA_CASE_NUMBER.search(line) or _JAVA_TERNARY_NUMBER.search(line) or _JAVA_MAP_NUMBER.search(line):
                sites.append(Site(rel, index, "c", f"{where}{'+'.join(t for t in sc.kinds_in_line(line) if t in MOB_TOKENS)}", text))
    return sites


# ---- scan, allow list, baseline ------------------------------------------------------------------------------

def files(root: Path) -> list[Path]:
    out = sorted((root / JAVA_ROOT).rglob("*.java")) if (root / JAVA_ROOT).is_dir() else []
    package = root / PY_ROOT
    if package.is_dir():
        excluded = tuple(root / p for p in sc.PY_EXCLUDED)
        out += [p for p in sorted(package.rglob("*.py"))
                if not any(p.is_relative_to(e) for e in excluded) and "__pycache__" not in p.parts]
    return out


def scan(root: Path = ROOT) -> list[Site]:
    sites: list[Site] = []
    for path in files(root):
        rel = path.relative_to(root).as_posix()
        if is_home(rel):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        sites += scan_java(text, rel) if path.suffix == ".java" else scan_python(text, rel)
    return sites


def load_allow(path: Path = ALLOW) -> dict[str, str]:
    """{site key: reason}; one line each, 'key | reason', blank lines and # lines ignored."""
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                key, _, reason = line.partition(" | ")
                out[key.strip()] = reason.strip()
    return out


def harm_sites(sites: list[Site], allow: dict[str, str]) -> list[Site]:
    return [s for s in sites if s.key not in allow]


def by_file(sites: list[Site]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for site in sites:
        out.setdefault(site.path, []).append(site.key)
    return {name: sorted(keys) for name, keys in sorted(out.items())}


def load_baseline(path: Path = BASELINE) -> dict[str, list[str]]:
    return json.loads(path.read_text()) if path.exists() else {}


def new_sites(harm: list[Site], baseline: dict[str, list[str]]) -> list[Site]:
    """Harm sites beyond what the baseline holds for the same key (a multiset, so a second copy is new)."""
    remaining = Counter(key for keys in baseline.values() for key in keys)
    out = []
    for site in harm:
        if remaining[site.key] > 0:
            remaining[site.key] -= 1
        else:
            out.append(site)
    return out


def lowered(harm: list[Site], baseline: dict[str, list[str]]) -> dict[str, list[str]]:
    """The baseline minus every key no longer found as harm; never gains a key."""
    present = Counter(s.key for s in harm)
    out: dict[str, list[str]] = {}
    for name, keys in baseline.items():
        kept = []
        for key in keys:
            if present[key] > 0:
                present[key] -= 1
                kept.append(key)
        if kept:
            out[name] = kept
    return out


def stale_allow(sites: list[Site], allow: dict[str, str]) -> list[str]:
    present = {s.key for s in sites}
    return sorted(k for k in allow if k not in present)


def format_report(sites: list[Site], allow: dict[str, str], baseline: dict[str, list[str]]) -> str:
    harm = harm_sites(sites, allow)
    per_class = Counter(s.cls for s in harm)
    lines = [f"harm sites: {len(harm)} in {len({s.path for s in harm})} files   "
             f"(baseline {sum(len(v) for v in baseline.values())}; allowed {len(sites) - len(harm)})",
             "by class: " + ", ".join(f"{c} {n}" for c, n in sorted(per_class.items())), "", "harm by file (top 20):"]
    ranked = Counter(s.path for s in harm).most_common(20)
    lines += [f"  {n:4d}  {name}" for name, n in ranked]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--allow", type=Path, default=ALLOW)
    parser.add_argument("--sites", action="store_true", help="list every site: path:line [class] status key | text")
    parser.add_argument("--update", action="store_true", help="rewrite the baseline, only downward")
    parser.add_argument("--allow-raise", action="store_true", help="with --update: write every current harm site")
    args = parser.parse_args(argv)
    sites = scan(args.root)
    allow = load_allow(args.allow)
    harm = harm_sites(sites, allow)
    baseline = load_baseline(args.baseline)
    if args.sites:
        for s in sites:
            status = "allowed" if s.key in allow else "HARM"
            print(f"{s.path}:{s.line}\t{s.cls}\t{status}\t{s.key}\t{s.text}")
        return 0
    print(format_report(sites, allow, baseline))
    fresh = new_sites(harm, baseline)
    if fresh:
        print("\nnew harm sites (not allowed, not in the baseline):\n  " + "\n  ".join(map(repr, fresh)))
    stale = stale_allow(sites, allow)
    if stale:
        print("\nallow list keys that match no site:\n  " + "\n  ".join(stale))
    if args.update:
        written = by_file(harm) if args.allow_raise else lowered(harm, baseline)
        args.baseline.write_text(json.dumps(written, indent=1, sort_keys=True) + "\n")
        print(f"\nbaseline written: {sum(len(v) for v in written.values())} harm sites")
        return 0
    return 1 if fresh else 0


if __name__ == "__main__":
    sys.exit(main())