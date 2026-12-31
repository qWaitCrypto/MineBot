import os
import signal
import sys
import threading
import time
from pathlib import Path
from time import monotonic as watchdog_clock  # replay tests patch time.monotonic to a recorded clock

import pytest

_CI = bool(os.environ.get("GITHUB_ACTIONS"))
_RSS_CAP = int(os.environ.get("MINEBOT_TEST_RSS_CAP_MB", "4096")) * 1024 * 1024
_TEST_SECONDS_CAP = float(os.environ.get("MINEBOT_TEST_SECONDS_CAP", "600"))
_FULL_SUITE_ITEMS = 500
_running = {"test": None, "since": 0.0, "stopped": None, "config": None}


def _live_run() -> bool:
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if b"real_server_session" in cmdline.read_bytes():
                return True
        except OSError:
            continue
    return False


def _watchdog() -> None:
    page = os.sysconf("SC_PAGE_SIZE")
    statm = Path("/proc/self/statm")
    while True:
        time.sleep(0.2)
        rss = int(statm.read_text().split()[1]) * page
        test, since = _running["test"], _running["since"]
        if rss > _RSS_CAP:
            reason = f"resident memory {rss >> 20} MiB passed the {_RSS_CAP >> 20} MiB cap"
        elif test and watchdog_clock() - since > _TEST_SECONDS_CAP:
            reason = f"one test ran past {_TEST_SECONDS_CAP:.0f} s"
        else:
            continue
        _running["stopped"] = (
            f"minebot test guard: {reason} during {test}. The desktops are shared with live runs; "
            "a runaway test once took WSL and a live run down. Patch delay constants, never asyncio.sleep."
        )
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(10)
        os._exit(3)


def pytest_configure(config):
    _running["config"] = config
    if sys.platform.startswith("linux"):
        threading.Thread(target=_watchdog, name="minebot-test-guard", daemon=True).start()


def pytest_collection_finish(session):
    if _CI or os.environ.get("MINEBOT_FULL_SUITE") == "1":
        return
    items = session.items
    if len(items) > _FULL_SUITE_ITEMS:
        pytest.exit(
            f"{len(items)} tests collected: run the files your change touches and their neighbours. "
            "The full suite overloads the shared desktop; set MINEBOT_FULL_SUITE=1 only when the user asks for it.",
            returncode=4,
        )
    files = {item.path for item in items}
    if len(files) > 1 and _live_run():
        pytest.exit(
            f"a live run is up (real_server_session) and {len(files)} test files were collected: "
            "run one small file at most until the run ends.",
            returncode=4,
        )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    _running["test"], _running["since"] = item.nodeid, watchdog_clock()
    yield
    _running["test"] = None


def pytest_keyboard_interrupt(excinfo):
    if _running["stopped"]:
        _running["config"].pluginmanager.get_plugin("terminalreporter").write_line(_running["stopped"], red=True)
