"""Window process launcher (`pywebview` child process + browser fallback + headless mode)."""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any

UI_MODES = ("auto", "window", "browser", "headless")

#: What the window process writes to stderr when its window is gone. Cleaning up then takes it some seconds more.
WINDOW_CLOSED = "comp-window: closed"

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class WindowConfig:
    url: str
    health_url: str
    title: str
    icon: str = ""
    state_path: Path | None = None
    width: int = 1200
    height: int = 800
    frameless: bool = False
    transparent: bool = False
    background: str | None = None
    on_top: bool = False
    min_size: tuple[int, int] = (320, 240)
    drag_region: str | None = None
    ui_mode: str = "auto"


def has_pywebview() -> bool:
    return importlib.util.find_spec("webview") is not None


def _find_chromium_app_browser() -> str | None:
    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
            / "Microsoft"
            / "Edge"
            / "Application"
            / "msedge.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "Microsoft"
            / "Edge"
            / "Application"
            / "msedge.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "Google"
            / "Chrome"
            / "Application"
            / "chrome.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
            / "Google"
            / "Chrome"
            / "Application"
            / "chrome.exe",
        ]
        for p in candidates:
            if p.is_file():
                return str(p)
        for cmd in ("msedge", "chrome"):
            found = shutil.which(cmd)
            if found:
                return found
        return None
    for cmd in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(cmd)
        if found:
            return found
    return None


def open_in_browser(url: str, logger: logging.Logger | None = None) -> bool:
    browser = _find_chromium_app_browser()
    if browser:
        try:
            kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = _CREATE_NO_WINDOW
            subprocess.Popen([browser, f"--app={url}"], **kwargs)
            if logger:
                logger.info("window: opened browser app mode (%s)", browser)
            return True
        except OSError as exc:
            if logger:
                logger.warning("window: failed to launch %s (%s); falling back to webbrowser", browser, exc)
    try:
        webbrowser.open(url)
        if logger:
            logger.info("window: opened default browser (%s)", url)
        return True
    except Exception as exc:  # noqa: BLE001
        if logger:
            logger.warning("window: failed to open browser (%s)", exc)
        return False


class WindowProcess:
    """Manages a native `pywebview` child window or browser fallback for an app."""

    def __init__(self, config: WindowConfig, *, logger: logging.Logger | None = None) -> None:
        self._cfg = config
        self._log = logger or logging.getLogger("comp_sdk.window")
        self._proc: subprocess.Popen[bytes] | None = None
        self._closed = threading.Event()
        self._browser_opened = False

    @property
    def is_running(self) -> bool:
        """Whether the window is there. A process that only cleans up after its window can no longer show it."""
        return self._proc is not None and self._proc.poll() is None and not self._closed.is_set()

    def _effective_mode(self) -> str:
        mode = (self._cfg.ui_mode or "auto").strip().lower()
        if mode == "headless":
            return "headless"
        if mode == "browser":
            return "browser"
        if has_pywebview():
            return "window"
        return "browser"

    def _build_cmd(self) -> list[str]:
        c = self._cfg
        cmd = [
            sys.executable,
            "-m",
            "comp_sdk.window_runner",
            "--url",
            c.url,
            "--title",
            c.title,
            "--health",
            c.health_url,
            "--parent-pid",
            str(os.getpid()),
            "--width",
            str(c.width),
            "--height",
            str(c.height),
        ]
        if c.icon:
            cmd.extend(["--icon", c.icon])
        if c.state_path is not None:
            cmd.extend(["--state", str(c.state_path)])
        if c.frameless:
            cmd.append("--frameless")
        if c.transparent:
            cmd.append("--transparent")
        if c.background:
            cmd.extend(["--background", c.background])
        if c.on_top:
            cmd.append("--on-top")
        if c.min_size:
            cmd.extend(["--min-size", f"{c.min_size[0]}x{c.min_size[1]}"])
        if c.drag_region:
            cmd.extend(["--drag-region", c.drag_region])
        return cmd

    def show(self) -> bool:
        mode = self._effective_mode()
        if mode == "headless":
            return False
        if mode == "browser":
            if not self._browser_opened:
                self._browser_opened = open_in_browser(self._cfg.url, self._log)
            return self._browser_opened

        if self.is_running and self._send_cmd("show"):
            return True

        cmd = self._build_cmd()
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.PIPE,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        try:
            self._proc = subprocess.Popen(cmd, **kwargs)
            self._closed = threading.Event()
            threading.Thread(target=self._follow, args=(self._proc, self._closed), name="comp-window-log", daemon=True).start()
            self._log.info("window: launched window_runner (pid=%d, url=%s)", self._proc.pid, self._cfg.url)
            return True
        except OSError as exc:
            self._log.warning("window: failed to launch window_runner (%s); falling back to browser", exc)
            self._browser_opened = open_in_browser(self._cfg.url, self._log)
            return self._browser_opened

    def _follow(self, proc: subprocess.Popen[bytes], closed: threading.Event) -> None:
        """Notice that the window was closed, and keep what its process says in our log."""
        assert proc.stderr is not None
        with contextlib.suppress(OSError, ValueError):
            for raw in proc.stderr:
                line = raw.decode("utf-8", errors="replace").rstrip()
                if line == WINDOW_CLOSED:
                    closed.set()
                elif line:
                    self._log.info("window[%d]: %s", proc.pid, line)

    def _send_cmd(self, cmd_name: str) -> bool:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False
        try:
            payload = (json.dumps({"cmd": cmd_name}) + "\n").encode("utf-8")
            proc.stdin.write(payload)
            proc.stdin.flush()
            return True
        except OSError:
            return False

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            self._send_cmd("close")
            with contextlib.suppress(OSError):
                if proc.stdin is not None:
                    proc.stdin.close()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        proc.kill()
        self._proc = None

    def stop(self) -> None:
        self.close()

    async def wait(self) -> int:
        proc = self._proc
        if proc is None:
            return 0
        return await asyncio.to_thread(proc.wait)
