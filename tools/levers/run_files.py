"""Where a run's trace, client log and model inputs are, plain or gzipped, and how to read them as text.

A run may have its files gzipped to save disk: session/trace.jsonl.gz, session/client.log.gz,
model-inputs.jsonl.gz. Every analysis tool finds and opens them here, so each reads a gzipped run exactly
as it reads a plain one. Where both forms exist, the plain file wins.
"""
from __future__ import annotations

import gzip
from pathlib import Path
from typing import TextIO


def _find(name: str, homes) -> Path | None:
    for home in homes:
        for candidate in (home / name, home / f"{name}.gz"):
            if candidate.is_file():
                return candidate
    return None


def trace(run: Path) -> Path:
    """The trace of a run dir (session/trace.jsonl), of a session dir (trace.jsonl), or a trace file itself."""
    run = Path(run)
    if run.is_file():
        return run
    found = _find("trace.jsonl", (run / "session", run))
    if found is None:
        raise FileNotFoundError(f"no trace.jsonl or trace.jsonl.gz under {run}")
    return found


def client_log(run: Path) -> Path | None:
    """The client log beside the run's trace; None when the client logged nothing."""
    return _find("client.log", (trace(run).parent,))


def model_inputs(run: Path) -> Path | None:
    """The run's captured model inputs, in the run dir or its session dir; None when none were captured."""
    home = trace(run).parent
    return _find("model-inputs.jsonl", (home, home.parent))


def open_text(path: Path) -> TextIO:
    """The file as a text stream, decompressed when its name ends in .gz."""
    opener = gzip.open if Path(path).suffix == ".gz" else open
    return opener(path, "rt", encoding="utf-8", errors="replace")
