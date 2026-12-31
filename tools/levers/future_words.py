"""Find frame wording that predicts what another creature will do.

The frames Decision reads say what is observed and the geometry as it stands, never a forecast of another
creature's action: no "can shoot", "can strike", "at the earliest" or
"within N s" about a creature. The Body's own statements about its own actions (a run "until" something holds,
the seconds a switch leaves it without an action) use none of these words.

Run from anywhere: `python tools/levers/future_words.py` lists every string literal in the frame modules that
carries such words, as file:line and the literal; it exits 1 when there is one. tests/unit/test_future_words.py
fails on any. Docstrings and comments are not frame text and are not read.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# The modules that write the text of Decision's frames.
FRAME_MODULES = (
    "minebot/app/reflex_question.py",
    "minebot/app/direct_call_supervision.py",
    "minebot/app/body_loop.py",
    "minebot/app/ledger.py",
    "minebot/app/ladder_view.py",
)
FORECAST = re.compile(
    r"\bcan (?:still )?(?:shoot|strike|blast|reach|hurt|hit|act)\b"
    r"|\bearliest\b"
    r"|\bwithin (?:\{[^}]*\}|\d+(?:\.\d+)?) ?(?:s|seconds?)\b",
    re.IGNORECASE)
# Literals that carry such words about no creature, by module and a part of the literal, with why.
ALLOWED = {
    ("minebot/app/ledger.py", "the pace written for it is"): "the Agent's own pace for a need, not a creature's act",
}


def _text(node: ast.AST) -> str | None:
    """A string literal as written, an f-string's fields as {name}."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(part.value if isinstance(part, ast.Constant) else "{" + ast.unparse(part.value) + "}"
                       for part in node.values)
    return None


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                found.add(id(first.value))
    return found


def forecasts(source: str, name: str = "<source>") -> list[tuple[str, int, str]]:
    """Every string literal of this source that carries forecast words: (name, line, literal)."""
    tree = ast.parse(source)
    skip = _docstrings(tree)
    inner = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
    found = []
    for node in ast.walk(tree):
        if id(node) in skip or id(node) in inner:
            continue
        text = _text(node)
        if text and FORECAST.search(text):
            found.append((name, node.lineno, text))
    return sorted(found, key=lambda row: (row[0], row[1]))


def scan(root: Path = ROOT) -> list[tuple[str, int, str]]:
    found = [row for module in FRAME_MODULES for row in forecasts((root / module).read_text(encoding="utf-8"), module)]
    return [row for row in found if not any(row[0] == module and part in row[2] for module, part in ALLOWED)]


def main() -> int:
    found = scan()
    for name, line, text in found:
        print(f"{name}:{line}: {text!r}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
