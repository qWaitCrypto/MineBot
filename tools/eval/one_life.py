"""Wait for a single-life trial to finish. The launcher owns shutdown and the overall timeout."""
import json
import sys
import time
from pathlib import Path


def wait_for_death(run: Path, grace_s: float = 60) -> str | None:
    """Follow complete trace rows. Allow the Body to settle and the Agent to record its result."""
    trace = run / "session" / "trace.jsonl"
    offset = 0
    deadline = None
    settled = recorded = False
    while not (run / "stop.log").exists():
        if trace.exists():
            with trace.open("rb") as stream:
                stream.seek(offset)
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    offset += len(line)
                    if deadline is None and b'reflex_death' not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    event = row.get("event")
                    if deadline is None:
                        if event == "reflex_death":
                            deadline = time.monotonic() + grace_s
                        continue
                    if event == "reflex_death_settled":
                        settled = True
                    if event == "tool_result" and row.get("tool") == "checkpoint_task":
                        result = row.get("full_result") or {}
                        checkpoint = (result.get("metrics") or {}).get("checkpoint") or {}
                        if result.get("success") and checkpoint.get("disposition") == "complete":
                            recorded = True
                    if settled and recorded:
                        return "death settled and task result recorded"
        if deadline is not None and time.monotonic() >= deadline:
            return f"death grace elapsed (settled={settled}, recorded={recorded})"
        time.sleep(1)
    return None


if __name__ == "__main__":
    reason = wait_for_death(Path(sys.argv[1]))
    if not reason:
        sys.exit(1)
    print(reason)
