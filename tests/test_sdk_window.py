"""The process of the native window, as the app sees it. The child here is a stand-in without a window."""
from __future__ import annotations

import sys
import time

import pytest

from comp_sdk._window import WINDOW_CLOSED, WindowConfig, WindowProcess

#: Says so when it starts and for each command; with "closes", its window is gone but the process stays
CHILD = f"""
import sys, time
print("started", file=sys.stderr, flush=True)
print({WINDOW_CLOSED!r} if sys.argv[1] == "closes" else "stays", file=sys.stderr, flush=True)
for line in sys.stdin:
    print("got " + line.strip(), file=sys.stderr, flush=True)
    if "close" in line:
        break
"""


@pytest.fixture
def window(monkeypatch, caplog):
    monkeypatch.setattr("comp_sdk._window.has_pywebview", lambda: True)
    caplog.set_level("INFO", logger="comp_sdk.window")
    made = WindowProcess(WindowConfig("http://127.0.0.1:1/", "http://127.0.0.1:1/", "t", ui_mode="window"))
    yield made
    made.close()


def wait_for(condition) -> None:
    end = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.02)


def test_a_window_just_closed_is_opened_again_though_its_process_still_cleans_up(window, monkeypatch, caplog):
    how = ["closes"]
    monkeypatch.setattr(WindowProcess, "_build_cmd", lambda _self: [sys.executable, "-c", CHILD, how[0]])
    assert window.show()
    first = window._proc
    wait_for(lambda: not window.is_running)
    assert first.poll() is None  # it would take "show" and do nothing
    how[0] = "stays"
    assert window.show()
    assert window._proc is not first and window.is_running

    wait_for(lambda: "stays" in caplog.text)  # what the child says is kept in the log of the app
    second = window._proc
    assert window.show() and window._proc is second  # an open window is only brought to the front
    wait_for(lambda: 'got {"cmd": "show"}' in caplog.text)
    first.stdin.close()
    first.wait(10)


def test_a_window_process_that_died_is_started_again(window, monkeypatch):
    monkeypatch.setattr(WindowProcess, "_build_cmd", lambda _self: [sys.executable, "-c", CHILD, "stays"])
    assert window.show()
    first = window._proc
    first.kill()
    first.wait(10)
    assert window.show() and window._proc is not first
