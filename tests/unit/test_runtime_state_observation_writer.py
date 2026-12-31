"""Tool observations are written off the event loop without stalling it."""

import time

from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore


def test_observations_written_off_the_loop_are_read_back_at_once(tmp_path):
    store = RuntimeStateStore(tmp_path / "state.sqlite3")
    scope = RuntimeScope("s", "w", "Bot")
    try:
        started = time.monotonic()
        handles = [
            store.create_tool_observation(
                scope, tool_name="move_to", tool_call_id=f"call-{index}",
                result={"success": True, "reason": "arrived", "index": index}, complete=True,
            )["handle"]
            for index in range(5)
        ]
        # The writer thread must not wait on its own queue: five writes and a
        # read back take well under the two seconds one such wait costs.
        record = store.get_tool_observation(scope, handles[-1])
        assert time.monotonic() - started < 1.5
        assert record is not None and record["tool_call_id"] == "call-4"
        assert all(store.get_tool_observation(scope, handle) for handle in handles)
        store.flush()
        assert store.query_tool_observations(scope, tool_name="move_to")["total_matches"] == 5
        assert store._write_failures == 0
        # The one write connection: no fsync on each commit, no checkpoint inside one.
        writer = store._connection
        assert writer.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert writer.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
    finally:
        store.close()
