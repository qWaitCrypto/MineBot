from types import SimpleNamespace
import time

from minebot.app.body_control import BodyControlSnapshot
from minebot.app.body_handoff import BodyHandoffLedger
from minebot.app.runner import AgentRuntime


def test_body_control_claim_listener_links_transfer_id():
    events = []
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.body_handoffs = BodyHandoffLedger(lambda event, **fields: events.append((event, fields)))
    runtime.body_loop = SimpleNamespace(_set_state=lambda *_args: None)
    runtime._trace_body_control = lambda *_args: None
    runtime.work_records = SimpleNamespace(lease_changed=lambda *_args: None)
    runtime._legs_lease_changed = lambda: None
    runtime.reflex_manager = None
    runtime._handoff_transfer_ids = {}
    now = time.monotonic()
    runtime.body_handoffs.start_stop(stop_id="stop-1", old_claim_id="old", old_holder="agent_plan", reason="danger", at=now - 0.2)
    runtime.body_handoffs.stop(stop_id="stop-1", native_stopped=True, at=now - 0.1)
    before = BodyControlSnapshot("none", None, 3, "settled", now - 0.1)
    after = BodyControlSnapshot("threat", "new", 4, "running", now, "protection", "commit")
    runtime._body_control_changed("claim", before, after, None)
    assert runtime._handoff_transfer_ids["new"] == "handoff-00000001"
    takeover = [fields for event, fields in events if event == "body_handoff_takeover"]
    assert takeover and takeover[0]["handoff_id"] == runtime._handoff_transfer_ids["new"]
