"""The posture handed to the Body, and the Body's own report of it checked against what was sent.

The Body prices a cell by the posture (what a health is worth in walking, the most a step may cost) and
ends some actions by it, so it needs the Agent's values as they stand. They
go over the control channel as the setPosture setting; only the fields the Body uses are sent. The Body says
the posture it holds in every sample (`posture`); fact_view keeps that as `body_posture` and the layer's own
value as `posture`, so the two can be compared: a Body that holds other values than were sent is a
contradiction of kind layer.

A Body that does not report a posture does not know the setting: nothing is sent to it, and it is said once.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from typing import Any

from minebot.app import fact_view, posture as posture_module

_LOG = logging.getLogger(__name__)
CLAIM = "posture"
REPORTED = fact_view.BODY_POSTURE
# Samples (one version each) the Body must have taken after a push before what it reports is judged: the
# first one may have been taken before the setting arrived.
SETTLE_SAMPLES = 2
_told: set[str] = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _told:
        _told.add(key)
        _LOG.warning(message, *args)


def params_of(posture: Mapping[str, Any] | None) -> dict[str, Any]:
    """The fields of a posture the Body uses, the ones it has a value for."""
    posture = posture or {}
    return {field: posture[field] for field in posture_module.SENT if posture.get(field) is not None}


def push(body: Any, posture: Mapping[str, Any] | None) -> bool:
    """Send the posture to the Body; True when it took it. A Body that does not know the setting is left
    alone: no sending, said once in the log."""
    params = params_of(posture)
    if not params:
        return False
    setter = getattr(body, "set_posture", None)
    if not callable(setter):
        _say_once("no_setter", "the Body has no setPosture setting; the posture is not sent to it")
        return False
    try:
        setter(params)
    except Exception as exc:
        _say_once("rejected", "the Body did not take setPosture (%s: %s); the posture is not sent to it",
                  type(exc).__name__, str(exc)[:200])
        return False
    return True


class PostureLink:
    """Keeps the Body's posture the layer's posture: sends it at start, when it changes, when the Body is
    another one, and when the Body reports other values than were sent (once for each such report)."""

    def __init__(self, runtime: Any = None, *, spawn: Callable[[Callable[[], None]], Any] | None = None) -> None:
        self.runtime = runtime
        self._spawn = spawn or self._thread
        self._lock = threading.RLock()
        self._body: Any = None
        self._tried: dict[str, Any] | None = None
        self._sent: dict[str, Any] | None = None
        self._busy = False
        self._samples = 0
        self._last_seq: Any = None
        self._judged: tuple | None = None

    @staticmethod
    def _thread(work: Callable[[], None]) -> None:
        threading.Thread(target=work, name="posture-push", daemon=True).start()

    def sync(self, body: Any, view: Mapping[str, Any]) -> None:
        """Called with each view of the Body's facts. Does nothing until the Body reports a posture."""
        if body is None or REPORTED not in view:
            # A sample of the Body's state (it has the health) without a posture: this Body does not know it.
            if body is not None and "health" in view:
                _say_once("not_reported", "the Body does not report a posture in its state: it is not sent one")
            return
        want = params_of(view.get("posture"))
        if not want:
            return
        seq = fact_view.snapshot_seq(view)
        with self._lock:
            if self._busy:
                return
            if body is not self._body:
                self._body, self._tried, self._sent = body, None, None
            if seq is None or seq != self._last_seq:
                self._samples += 1
                self._last_seq = seq
            if want != self._tried:
                self._tried = dict(want)
                self._sent, self._samples = None, 0
                self._busy = True
                self._spawn(lambda: self._push(body, want))
                return
            if self._sent != want or self._samples < SETTLE_SAMPLES:
                return
            wrong = posture_module.differences(want, view.get(REPORTED))
            if not wrong:
                self._judged = None
                return
            key = (tuple(sorted(want.items())), tuple(sorted(wrong.items(), key=str)))
            if key == self._judged:
                return
            self._judged = key
            # What the Body holds is not what was sent: said once, and sent again.
            self._tried, self._sent = None, None
        self._contradiction(view, want, wrong)

    def _push(self, body: Any, want: dict[str, Any]) -> None:
        sent = push(body, want)
        with self._lock:
            self._busy = False
            self._sent = dict(want) if sent else None
            self._samples = 0
        if sent:
            trace = getattr(getattr(self.runtime, "trace", None), "emit", None)
            if callable(trace):
                trace("posture_pushed", posture=dict(want))

    def _contradiction(self, view: Mapping[str, Any], want: dict[str, Any], wrong: dict[str, Any]) -> None:
        event = fact_view.contradiction_event(
            "layer", dimension=view.get("dimension"), seen_at=fact_view.seen_at_of(view),
            record={"says": f"posture sent to the Body: {want}", "source": "posture"},
            perceived={"says": f"the Body reports {view.get(REPORTED)}", "source": "state.posture"},
            claim=CLAIM, why=f"fields the Body does not hold as sent: {sorted(wrong)}", fact={"sent": want, "reported": wrong},
            words=("The Body was sent " + ", ".join(f"{field} {want[field]:g}" for field in wrong) + " as its posture, yet it "
                   "reports " + ", ".join(f"{field} {wrong[field]}" for field in wrong) + "."))
        fact_view.emit_contradiction(self.runtime, event)
