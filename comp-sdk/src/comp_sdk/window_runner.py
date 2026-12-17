"""Standalone pywebview window runner launched as a child process by `comp_sdk`.

Invoked as:
    python -m comp_sdk.window_runner --url http://127.0.0.1:<port>/ ...

Provides:
- Waiting splash page with design-token colors and health-check polling
- Native file/folder dialog bridge (`window.pywebview.api.dialog`)
- Window control bridge (`window_state`, `window_set_on_top`, `window_hide`, `window_move`, etc.)
- Position, size, and Ctrl+Wheel / Ctrl+±/0 zoom persistence (`--state`)
- Parent process liveness watchdog (`--parent-pid`)
- Stdin JSON-line command pipe (`{"cmd": "show"}` / `{"cmd": "close"}` / EOF -> exit)

Exit codes:
- 0: Closed by user or via `{"cmd": "close"}`
- 1: Unhandled error
- 2: CLI usage error
- 3: Parent process exited or stdin pipe closed
- 4: Window did not appear within `SHOW_TIMEOUT_SEC`
"""
from __future__ import annotations

import argparse
import html as _html
import json
import logging
import math
import os
import re
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ._window import WINDOW_CLOSED

__all__ = ["main", "run"]

logger = logging.getLogger("comp_sdk.window_runner")

PROG = "comp-window-runner"

EXIT_CLOSED = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_PARENT_GONE = 3
EXIT_NOT_SHOWN = 4

OUTCOME_PARENT_GONE = "parent_gone"
OUTCOME_CLOSE_REQUESTED = "close_requested"
OUTCOME_NOT_SHOWN = "not_shown"

HEALTH_TIMEOUT_SEC = 10.0
POLL_SEC = 0.25
RETRY_SEC = 2.0
PROBE_TIMEOUT_SEC = 2.0
TICK_SEC = 0.25
SHOW_TIMEOUT_SEC = 90.0
SHOW_WAIT_LOG_SEC = 20.0

DEFAULT_WIDTH = 1200
DEFAULT_HEIGHT = 800
MIN_WIDTH = 320
MIN_HEIGHT = 240
MAX_SIDE = 10000
_POS_LIMIT = 100000
_IGNORE_POS_BELOW = -30000
VISIBLE_MIN = 48

ZOOM_MIN = 0.5
ZOOM_MAX = 3.0

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
FALLBACK_COLORS = {"bg": "#eef2f5", "ink": "#1a2430", "muted": "#5f7080"}
_TOKENS_CSS = Path(__file__).resolve().parent / "assets" / "comp-tokens.css"

_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_MIN_SIZE = re.compile(r"(\d{1,5})x(\d{1,5})")
MIN_SIZE_LO = 100
MIN_SIZE_HI = 8192
DRAG_REGION_MAX = 200

MinSize = tuple[int, int]
DEFAULT_MIN_SIZE: MinSize = (MIN_WIDTH, MIN_HEIGHT)
Rect = tuple[int, int, int, int]


def _loopback_url(text: str) -> str:
    try:
        u = urlsplit(text)
        _ = u.port
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid URL: {text}") from exc
    if u.scheme != "http" or u.hostname not in _LOOPBACK_HOSTS or u.username or u.password:
        raise argparse.ArgumentTypeError(f"Only loopback http://127.0.0.1:<port>/... URLs are allowed: {text}")
    return text


def _hex_color(text: str) -> str:
    if not _HEX_COLOR.fullmatch(text):
        raise argparse.ArgumentTypeError(f"Expected #rrggbb color, got {text!r}")
    return text


def _min_size(text: str) -> MinSize:
    m = _MIN_SIZE.fullmatch(text)
    if m is None:
        raise argparse.ArgumentTypeError(f"Expected <width>x<height>, got {text!r}")
    w, h = int(m.group(1)), int(m.group(2))
    if not (MIN_SIZE_LO <= w <= MIN_SIZE_HI and MIN_SIZE_LO <= h <= MIN_SIZE_HI):
        raise argparse.ArgumentTypeError(f"min_size values must be {MIN_SIZE_LO}..{MIN_SIZE_HI}")
    return (w, h)


def _drag_region(text: str) -> str:
    if not 1 <= len(text) <= DRAG_REGION_MAX:
        raise argparse.ArgumentTypeError(f"drag_region must be 1..{DRAG_REGION_MAX} chars")
    return text


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog=PROG,
        description="Standalone pywebview window runner for comp-sdk companion apps.",
    )
    p.add_argument("--url", required=True, type=_loopback_url, help="App GUI URL (http://127.0.0.1:<port>/)")
    p.add_argument("--title", default="Companion App", help="Window title")
    p.add_argument("--icon", default="", help="Icon character shown on the splash screen")
    p.add_argument("--state", type=Path, default=None, help="Path to window geometry/zoom state JSON")
    p.add_argument("--parent-pid", type=int, default=None, help="Parent process PID to watch")
    p.add_argument("--health", type=_loopback_url, default=None, help="Health check URL (defaults to --url)")
    p.add_argument("--width", type=int, default=DEFAULT_WIDTH, help="Default window width")
    p.add_argument("--height", type=int, default=DEFAULT_HEIGHT, help="Default window height")
    p.add_argument("--frameless", action="store_true", help="Frameless window")
    p.add_argument("--transparent", action="store_true", help="Request transparent window background")
    p.add_argument("--background", type=_hex_color, default=None, help="Window background color (#rrggbb)")
    p.add_argument("--on-top", dest="on_top", action="store_true", help="Keep window always on top")
    p.add_argument("--min-size", dest="min_size", type=_min_size, default=None, help="Minimum size WxH")
    p.add_argument("--drag-region", dest="drag_region", type=_drag_region, default=None, help="CSS drag selector")
    return p.parse_args(argv)


# ------------------------------------------------------------------ Window geometry & zoom persistence
@dataclass(frozen=True)
class WindowState:
    x: int | None
    y: int | None
    width: int
    height: int
    zoom: float = 1.0
    on_top: bool | None = None


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _num(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise TypeError(f"not a finite number: {v!r}")
    return float(v)


def _clamp_zoom(v: Any) -> float:
    try:
        return round(_clamp(_num(v), ZOOM_MIN, ZOOM_MAX), 2)
    except TypeError:
        return 1.0


def load_state(
    path: Path | None,
    *,
    min_size: MinSize = DEFAULT_MIN_SIZE,
    sized: bool = True,
) -> WindowState | None:
    if path is None:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("window state unreadable (%s): %s", path, exc)
        return None
    try:
        d = json.loads(text)
        if not isinstance(d, dict):
            raise TypeError("expected JSON object")
        x = d.get("x")
        y = d.get("y")
        if x is not None or y is not None:
            xf, yf = _num(x), _num(y)
            if abs(xf) > _POS_LIMIT or abs(yf) > _POS_LIMIT:
                raise ValueError("position out of bounds")
            x, y = int(xf), int(yf)
        if sized:
            w = int(_clamp(_num(d["width"]), min_size[0], MAX_SIDE))
            h = int(_clamp(_num(d["height"]), min_size[1], MAX_SIDE))
        else:
            w, h = min_size
        on_top = d.get("on_top")
        if on_top is not None and not isinstance(on_top, bool):
            on_top = None
        return WindowState(x=x, y=y, width=w, height=h, zoom=_clamp_zoom(d.get("zoom", 1.0)), on_top=on_top)
    except (ValueError, KeyError, TypeError) as exc:
        logger.warning("window state broken (%s): %s", path, exc)
        return None


def save_state(path: Path, state: WindowState, *, remember_size: bool = True) -> bool:
    path = Path(path)
    doc: dict[str, Any] = {"x": state.x, "y": state.y}
    if remember_size:
        doc.update(width=state.width, height=state.height)
    doc["zoom"] = state.zoom
    if state.on_top is not None:
        doc["on_top"] = state.on_top
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".window.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as exc:
        logger.warning("could not write window state %s: %s", path, exc)
        return False
    return True


def screen_rects(screens: Any) -> list[Rect]:
    rects: list[Rect] = []
    for s in screens or []:
        try:
            rects.append((int(s.x), int(s.y), int(s.width), int(s.height)))
        except (AttributeError, TypeError, ValueError):
            continue
    return rects


def _visible(x: int, y: int, w: int, h: int, rects: list[Rect]) -> bool:
    for rx, ry, rw, rh in rects:
        vw = min(x + w, rx + rw) - max(x, rx)
        vh = min(y + h, ry + rh) - max(y, ry)
        if vw >= min(VISIBLE_MIN, w) and vh >= min(VISIBLE_MIN, h):
            return True
    return False


def initial_geometry(
    saved: WindowState | None,
    width: int,
    height: int,
    rects: list[Rect],
    *,
    min_size: MinSize = DEFAULT_MIN_SIZE,
    frameless: bool = False,
) -> WindowState:
    mw, mh = min_size
    manifest_w = int(_clamp(width, mw, MAX_SIDE))
    manifest_h = int(_clamp(height, mh, MAX_SIDE))
    if saved is None:
        return WindowState(x=None, y=None, width=manifest_w, height=manifest_h, zoom=1.0)
    if frameless:
        saved = replace(saved, width=manifest_w, height=manifest_h)
    else:
        saved = replace(
            saved,
            width=int(_clamp(saved.width, mw, MAX_SIDE)),
            height=int(_clamp(saved.height, mh, MAX_SIDE)),
        )
    if saved.x is not None and saved.y is not None and rects and not _visible(saved.x, saved.y, saved.width, saved.height, rects):
        logger.warning("saved window position (%s, %s) is off-screen; letting OS place it", saved.x, saved.y)
        return replace(saved, x=None, y=None)
    return saved


def _system_dpi_scale() -> float | None:
    try:
        import ctypes

        dpi = int(ctypes.windll.user32.GetDpiForSystem())  # type: ignore[attr-defined]
        return dpi / 96.0 if dpi > 0 else None
    except Exception:  # noqa: BLE001
        return None


def display_scale(window: Any) -> float:
    for c in (getattr(getattr(window, "native", None), "scale_factor", None), _system_dpi_scale()):
        try:
            v = float(c)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if 0.5 <= v <= 8.0:
            return v
    return 1.0


def to_dip(window: Any, a: Any, b: Any) -> tuple[Any, Any]:
    scale = display_scale(window)
    if abs(scale - 1.0) < 0.01:
        return a, b
    try:
        return int(round(float(a) / scale)), int(round(float(b) / scale))
    except (TypeError, ValueError, OverflowError):
        return a, b


class StateStore:
    def __init__(
        self,
        path: Path | None,
        state: WindowState,
        *,
        min_size: MinSize = DEFAULT_MIN_SIZE,
        remember_size: bool = True,
    ) -> None:
        self._path = Path(path) if path is not None else None
        self._min_w, self._min_h = min_size
        self._remember_size = remember_size
        self._lock = threading.Lock()
        self.state = state
        self._dirty = False
        self._minimized = False
        self._maximized = False

    def _set(self, **kw: Any) -> None:
        with self._lock:
            new = replace(self.state, **kw)
            if new != self.state:
                self.state = new
                self._dirty = True

    def moved(self, x: Any, y: Any) -> None:
        if self._minimized or self._maximized:
            return
        try:
            xi, yi = int(_num(x)), int(_num(y))
        except TypeError:
            return
        if xi <= _IGNORE_POS_BELOW or yi <= _IGNORE_POS_BELOW or abs(xi) > _POS_LIMIT or abs(yi) > _POS_LIMIT:
            return
        self._set(x=xi, y=yi)

    def resized(self, w: Any, h: Any) -> None:
        if self._minimized or self._maximized or not self._remember_size:
            return
        try:
            wi, hi = int(_num(w)), int(_num(h))
        except TypeError:
            return
        if wi < self._min_w // 2 or hi < self._min_h // 2:
            return
        self._set(
            width=int(_clamp(wi, self._min_w, MAX_SIDE)),
            height=int(_clamp(hi, self._min_h, MAX_SIDE)),
        )

    def minimized(self, on: bool) -> None:
        self._minimized = bool(on)

    def maximized(self, on: bool) -> None:
        self._maximized = bool(on)

    def restored(self) -> None:
        self._minimized = self._maximized = False

    def set_zoom(self, z: Any) -> None:
        self._set(zoom=_clamp_zoom(z))

    def set_on_top(self, on: bool) -> None:
        self._set(on_top=bool(on))

    def flush(self) -> bool:
        if self._path is None:
            return False
        with self._lock:
            if not self._dirty:
                return False
            state, self._dirty = self.state, False
        if not save_state(self._path, state, remember_size=self._remember_size):
            with self._lock:
                self._dirty = True
            return False
        return True


# ------------------------------------------------------------------ Stdin command pipe
def _is_pipe(stream: Any) -> bool:
    if stream is None:
        return False
    try:
        return stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode)
    except (AttributeError, OSError, ValueError):
        return False


class Commands:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._show = False
        self._close = False
        self.eof = False

    def feed(self, line: str | bytes) -> None:
        if isinstance(line, bytes):
            line = line.decode("utf-8", errors="replace")
        line = line.strip()
        if not line:
            return
        try:
            cmd = json.loads(line).get("cmd")
        except (ValueError, AttributeError):
            logger.warning("ignored malformed command line: %r", line[:200])
            return
        with self._lock:
            if cmd == "show":
                self._show = True
            elif cmd == "close":
                self._close = True
            else:
                logger.warning("ignored unknown command: %r", cmd)

    def take_show(self) -> bool:
        with self._lock:
            v, self._show = self._show, False
            return v

    def close_requested(self) -> bool:
        with self._lock:
            return self._close

    def read_from(self, stream: Any) -> None:
        try:
            for raw in stream:
                self.feed(raw)
        except (OSError, ValueError) as exc:
            logger.warning("command pipe read failed: %s", exc)
        self.eof = True


def start_command_reader(cmds: Commands, stream: Any = None) -> threading.Thread | None:
    stream = sys.stdin if stream is None else stream
    if not _is_pipe(stream):
        return None
    t = threading.Thread(
        target=cmds.read_from,
        args=(getattr(stream, "buffer", stream),),
        name="comp-window-commands",
        daemon=True,
    )
    t.start()
    return t


# ------------------------------------------------------------------ Parent process watchdog
_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x00000102


def parent_watcher(pid: int) -> Callable[[], bool]:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = k32.OpenProcess(_SYNCHRONIZE, False, int(pid))
        if not handle:
            logger.warning("parent pid %s not reachable (error %s)", pid, ctypes.get_last_error())
            return lambda: False

        def alive_nt() -> bool:
            return k32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT

        return alive_nt

    ppid0 = os.getppid()

    def alive_posix() -> bool:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        if ppid0 == pid and os.getppid() != pid:
            return False
        return True

    return alive_posix


# ------------------------------------------------------------------ Health check & splash HTML
def http_probe(url: str, timeout: float = PROBE_TIMEOUT_SEC) -> bool:
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:  # noqa: BLE001
        return False


def read_token_colors(css_path: Path | None = None) -> dict[str, str]:
    path = Path(css_path) if css_path is not None else _TOKENS_CSS
    try:
        css = path.read_text(encoding="utf-8")
    except OSError:
        return dict(FALLBACK_COLORS)
    out: dict[str, str] = {}
    for key in FALLBACK_COLORS:
        m = re.search(r"--%s\s*:\s*([^;}{]+);" % re.escape(key), css)
        out[key] = m.group(1).strip() if m else FALLBACK_COLORS[key]
    return out


def build_wait_html(title: str, icon: str, url: str, *, colors: dict[str, str], unresponsive: bool) -> str:
    e = _html.escape
    if unresponsive:
        msg = (
            '<p class="msg">アプリが応答しません</p>'
            f'<p class="sub">宛先: <code>{e(url)}</code><br>応答があれば自動で開きます。</p>'
        )
    else:
        msg = '<p class="msg">起動を待っています…</p>'
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>{e(title)}</title>
<style>
html,body{{margin:0;height:100%;background:{e(colors['bg'])};color:{e(colors['ink'])};
  font-family:"Segoe UI","Hiragino Sans","Yu Gothic UI",sans-serif;}}
body{{display:flex;align-items:center;justify-content:center;text-align:center;}}
.icon{{font-size:48px;line-height:1;margin-bottom:12px;}}
.title{{font-size:18px;font-weight:600;margin:0 0 8px;}}
.msg{{font-size:14px;margin:0 0 6px;}}
.sub{{font-size:12px;color:{e(colors['muted'])};margin:0;}}
code{{user-select:all;}}
</style></head>
<body><div>
<div class="icon">{e(icon)}</div>
<p class="title">{e(title)}</p>
{msg}
</div></body></html>"""


# ------------------------------------------------------------------ Zoom & drag scripts
_ZOOM_JS = r"""
(function () {
  if (window.__compWindowZoom) { return; }
  window.__compWindowZoom = true;
  var MIN = __MIN__, MAX = __MAX__, STEP = 0.1;
  var z = __INITIAL__;
  var badge = null, badgeTimer = null;
  function show() {
    if (!document.body) { return; }
    if (!badge) {
      badge = document.createElement('div');
      badge.style.cssText = 'position:fixed;right:12px;bottom:12px;padding:4px 10px;border-radius:6px;' +
        'background:rgba(0,0,0,.65);color:#fff;font:12px sans-serif;z-index:2147483647;pointer-events:none;';
    }
    badge.textContent = Math.round(z * 100) + '%';
    if (!badge.parentNode) { document.body.appendChild(badge); }
    clearTimeout(badgeTimer);
    badgeTimer = setTimeout(function () { if (badge.parentNode) { badge.parentNode.removeChild(badge); } }, 800);
  }
  function apply(v, user) {
    z = Math.min(MAX, Math.max(MIN, Math.round(v * 100) / 100));
    document.documentElement.style.zoom = String(z);
    if (user) {
      show();
      try { window.pywebview && window.pywebview.api && window.pywebview.api.zoom_changed(z); } catch (e) {}
    }
  }
  window.addEventListener('wheel', function (e) {
    if (!e.ctrlKey || e.defaultPrevented) { return; }
    e.preventDefault();
    apply(z + (e.deltaY < 0 ? STEP : -STEP), true);
  }, { passive: false });
  window.addEventListener('keydown', function (e) {
    if (!(e.ctrlKey || e.metaKey) || e.altKey || e.defaultPrevented) { return; }
    var k = e.key;
    if (k === '+' || k === '=' || k === ';') { apply(z + STEP, true); }
    else if (k === '-' || k === '_') { apply(z - STEP, true); }
    else if (k === '0') { apply(1, true); }
    else { return; }
    e.preventDefault();
  });
  apply(z, false);
})();
"""


def zoom_script(initial: float) -> str:
    return (
        _ZOOM_JS.replace("__MIN__", repr(ZOOM_MIN))
        .replace("__MAX__", repr(ZOOM_MAX))
        .replace("__INITIAL__", repr(_clamp_zoom(initial)))
    )


_DRAG_JS = r"""
(function () {
  if (window.__compWindowDrag) { return; }
  window.__compWindowDrag = true;
  var SEL = __SELECTOR__;
  var THRESHOLD = 3;
  var NODRAG = 'a,button,input,select,textarea,[contenteditable]:not([contenteditable="false"]),[data-comp-nodrag]';
  var down = null, dragging = false, lastX = 0, lastY = 0, pend = null, raf = 0, dragged = false;
  function api() { return window.pywebview && window.pywebview.api; }
  function matches(t) {
    if (!t || !t.closest) { return false; }
    try { return !!t.closest(SEL) && !t.closest(NODRAG); } catch (e) { return false; }
  }
  function send() {
    raf = 0;
    if (!pend) { return; }
    var dx = pend.x - lastX, dy = pend.y - lastY;
    if (dx === 0 && dy === 0) { return; }
    lastX = pend.x; lastY = pend.y;
    try { api().window_move(dx, dy); } catch (e) {}
  }
  function finish() {
    if (dragging) { send(); dragged = true; setTimeout(function () { dragged = false; }, 0); }
    down = null; dragging = false; pend = null;
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
  }
  window.addEventListener('mousedown', function (e) {
    if (e.button !== 0 || !matches(e.target)) { return; }
    down = { x: e.screenX, y: e.screenY }; dragging = false; pend = null;
  }, true);
  window.addEventListener('mousemove', function (e) {
    if (!down) { return; }
    if (!dragging) {
      if (Math.hypot(e.screenX - down.x, e.screenY - down.y) < THRESHOLD) { return; }
      dragging = true; lastX = down.x; lastY = down.y;
    }
    pend = { x: e.screenX, y: e.screenY };
    if (!raf) { raf = requestAnimationFrame(send); }
  }, true);
  window.addEventListener('mouseup', function (e) { if (e.button === 0) { finish(); } }, true);
  window.addEventListener('blur', finish);
  window.addEventListener('click', function (e) {
    if (dragged) { e.stopPropagation(); e.preventDefault(); dragged = false; }
  }, true);
})();
"""


def drag_script(selector: str) -> str:
    return _DRAG_JS.replace("__SELECTOR__", json.dumps(selector))


def visibility_script(visible: bool) -> str:
    v = "true" if visible else "false"
    return (
        "(function(){document.documentElement.dataset.compVisible="
        + ("'1'" if visible else "'0'")
        + ";window.dispatchEvent(new CustomEvent('comp-window-visibility',{detail:{visible:"
        + v
        + "}}));})();"
    )


# ------------------------------------------------------------------ Window control & JS Bridge
@dataclass
class ViewState:
    on_top: bool = False
    visible: bool = True
    frameless: bool = False


def set_window_on_top(window: Any, on: bool) -> None:
    if sys.platform == "win32":
        import ctypes

        hwnd = ctypes.c_void_p(int(window.native.Handle.ToInt64()))
        u32 = ctypes.windll.user32
        HWND_TOP, HWND_TOPMOST, HWND_NOTOPMOST = 0, -1, -2
        flags = 0x1 | 0x2 | 0x10  # NOSIZE | NOMOVE | NOACTIVATE
        u32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_TOPMOST if on else HWND_NOTOPMOST), 0, 0, 0, 0, flags)
        if on:
            u32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_TOP), 0, 0, 0, 0, flags)
    else:
        window.on_top = bool(on)


def bring_to_front(window: Any, *, on_top: bool = False) -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            hwnd = ctypes.c_void_p(int(window.native.Handle.ToInt64()))
            u32 = ctypes.windll.user32
            SW_RESTORE, HWND_TOPMOST, HWND_NOTOPMOST = 9, -1, -2
            flags = 0x1 | 0x2 | 0x40  # NOSIZE | NOMOVE | SHOWWINDOW
            u32.ShowWindow(hwnd, SW_RESTORE)
            u32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0, flags)
            if not on_top:
                u32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_NOTOPMOST), 0, 0, 0, 0, flags)
            u32.SetForegroundWindow(hwnd)
        else:
            window.restore()
            window.show()
    except Exception:  # noqa: BLE001
        logger.warning("could not bring window to front", exc_info=True)


class WindowOps:
    def __init__(self, window: Any, store: StateStore, view: ViewState) -> None:
        self._window = window
        self._store = store
        self.view = view
        self._lock = threading.Lock()
        self._anchor: tuple[float, float] | None = None

    def signal_visibility(self) -> None:
        try:
            self._window.evaluate_js(visibility_script(self.view.visible))
        except Exception:  # noqa: BLE001
            pass

    def move(self, dx: float, dy: float) -> None:
        with self._lock:
            scale = display_scale(self._window)
            ax, ay = float(self._window.x) / scale, float(self._window.y) / scale
            if self._anchor is None or abs(self._anchor[0] - ax) > 2 or abs(self._anchor[1] - ay) > 2:
                self._anchor = (ax, ay)
            self._anchor = (self._anchor[0] + dx, self._anchor[1] + dy)
            self._window.move(int(round(self._anchor[0])), int(round(self._anchor[1])))

    def set_on_top(self, on: bool) -> None:
        set_window_on_top(self._window, on)
        self.view.on_top = bool(on)
        self._store.set_on_top(on)

    def hide(self) -> None:
        self._window.hide()
        self.view.visible = False
        self.signal_visibility()

    def front(self) -> None:
        was_hidden = not self.view.visible
        if was_hidden:
            try:
                self._window.show()
            except Exception:  # noqa: BLE001
                logger.warning("could not show hidden window", exc_info=True)
        bring_to_front(self._window, on_top=self.view.on_top)
        if was_hidden:
            self.view.visible = True
            self.signal_visibility()

    def state(self) -> dict[str, Any]:
        w = self._window
        st = self._store.state

        def _get(name: str, fallback: Any) -> Any:
            try:
                return getattr(w, name)
            except Exception:  # noqa: BLE001
                return fallback

        return {
            "status": "ok",
            "x": _get("x", st.x),
            "y": _get("y", st.y),
            "width": _get("width", st.width),
            "height": _get("height", st.height),
            "on_top": self.view.on_top,
            "visible": self.view.visible,
            "frameless": self.view.frameless,
        }


def _dialog_type(webview: Any, kind: str) -> Any:
    fd = getattr(webview, "FileDialog", None)
    if fd is not None:
        return getattr(fd, kind)
    return getattr(webview, f"{kind}_DIALOG")


def _dialog_paths(result: Any) -> list[str]:
    if result is None:
        return []
    if isinstance(result, str):
        return [result] if result else []
    if isinstance(result, (list, tuple)):
        out: list[str] = []
        for r in result:
            if isinstance(r, (list, tuple)):
                out.extend(str(x) for x in r if x)
            elif r:
                out.append(str(r))
        return out
    return [str(result)]


class Bridge:
    """JS API exposed to the page via `window.pywebview.api`."""

    def __init__(self, store: StateStore, *, window: Any = None, webview: Any = None, ops: WindowOps | None = None) -> None:
        self._store = store
        self._window = window
        self._webview = webview
        self._ops = ops

    def zoom_changed(self, zoom: Any) -> dict[str, Any]:
        self._store.set_zoom(zoom)
        return {"status": "ok", "zoom": self._store.state.zoom}

    def window_state(self) -> dict[str, Any]:
        if self._ops is None:
            return {"status": "error", "message": "the window is not ready"}
        return self._ops.state()

    def window_move(self, dx: Any, dy: Any) -> dict[str, Any]:
        if self._ops is None:
            return {"status": "error", "message": "the window is not ready"}
        try:
            self._ops.move(_num(dx), _num(dy))
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "message": str(exc)}
        return {"status": "ok"}

    def window_set_on_top(self, on: Any) -> dict[str, Any]:
        if not isinstance(on, bool):
            return {"status": "error", "message": "on must be true or false"}
        if self._ops is None:
            return {"status": "error", "message": "the window is not ready"}
        try:
            self._ops.set_on_top(on)
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "message": str(exc)}
        return {"status": "ok"}

    def window_hide(self) -> dict[str, Any]:
        if self._ops is None:
            return {"status": "error", "message": "the window is not ready"}
        try:
            self._ops.hide()
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "message": str(exc)}
        return {"status": "ok"}

    def window_reveal(self) -> dict[str, Any]:
        if self._ops is None:
            return {"status": "error", "message": "the window is not ready"}
        self._ops.front()
        return {"status": "ok"}

    def window_set_extent(self, _l: Any = 0, _t: Any = 0, _r: Any = 0, _b: Any = 0) -> dict[str, Any]:
        return {"status": "ok"}

    def window_set_shape(self, _rects: Any = None) -> dict[str, Any]:
        return {"status": "ok"}

    def dialog(self, kind: Any, options: Any = None) -> dict[str, Any]:
        kinds = {"folder": "FOLDER", "open": "OPEN", "save": "SAVE"}
        if kind not in kinds:
            return {"status": "error", "message": f"unknown kind {kind!r} (folder / open / save)"}
        opts = options if isinstance(options, dict) else {}
        if self._window is None or self._webview is None:
            return {"status": "error", "message": "the window is not ready"}
        kwargs: dict[str, Any] = {"dialog_type": _dialog_type(self._webview, kinds[kind])}
        directory = opts.get("directory")
        if isinstance(directory, str) and directory:
            kwargs["directory"] = directory
        types = opts.get("file_types")
        if isinstance(types, (list, tuple)) and all(isinstance(t, str) for t in types) and types:
            kwargs["file_types"] = tuple(types)
        name = opts.get("save_filename")
        if kind == "save" and isinstance(name, str) and name:
            kwargs["save_filename"] = name
        if kind == "open" and opts.get("multiple") is True:
            kwargs["allow_multiple"] = True
        try:
            result = self._window.create_file_dialog(**kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.exception("dialog failed (kind=%s)", kind)
            return {"status": "error", "message": str(exc)}
        paths = _dialog_paths(result)
        if not paths:
            return {"status": "cancelled"}
        return {"status": "ok", "path": paths[0], "paths": paths}


# ------------------------------------------------------------------ Controller
class Controller:
    def __init__(
        self,
        *,
        url: str,
        probe: Callable[[], bool],
        load_url: Callable[[str], Any],
        show_unresponsive: Callable[[], Any],
        parent_alive: Callable[[], bool] | None,
        show_requested: Callable[[], bool],
        close_requested: Callable[[], bool],
        bring_to_front_fn: Callable[[], Any],
        close_window: Callable[[], Any],
        persist: Callable[[], Any],
        window_ready: Callable[[], bool] | None = None,
        abandon: Callable[[str], Any] = lambda _outcome: None,
    ) -> None:
        self._url = url
        self._probe = probe
        self._load_url = load_url
        self._show_unresponsive = show_unresponsive
        self._parent_alive = parent_alive
        self._show_requested = show_requested
        self._close_requested = close_requested
        self._front = bring_to_front_fn
        self._close = close_window
        self._persist = persist
        self._window_ready = window_ready
        self._abandon = abandon
        self._t0: float | None = None
        self._next_probe = 0.0
        self.loaded = False
        self.unresponsive_shown = False
        self.waiting_logged = False
        self.outcome: str | None = None

    def step(self) -> str | None:
        now = time.monotonic()
        if self._t0 is None:
            self._t0 = now
            self._next_probe = now
        if self._parent_alive is not None and not self._parent_alive():
            self._persist()
            self.outcome = OUTCOME_PARENT_GONE
            self._close_or_abandon()
            return self.outcome
        if self._close_requested():
            self._persist()
            self.outcome = OUTCOME_CLOSE_REQUESTED
            self._close_or_abandon()
            return self.outcome
        up = self.loaded or self._window_up(now)
        if self.outcome == OUTCOME_NOT_SHOWN:
            return self.outcome
        if self._show_requested() and up:
            self._front()
        if not self.loaded and up and now >= self._next_probe:
            if self._probe():
                self._load_url(self._url)
                self.loaded = True
            else:
                if not self.unresponsive_shown and now - self._t0 >= HEALTH_TIMEOUT_SEC:
                    self._show_unresponsive()
                    self.unresponsive_shown = True
                self._next_probe = now + (RETRY_SEC if self.unresponsive_shown else POLL_SEC)
        self._persist()
        return None

    def _close_or_abandon(self) -> None:
        if self.loaded or self._window_ready is None or self._window_ready():
            self._close()
        else:
            self._abandon(self.outcome or OUTCOME_CLOSE_REQUESTED)

    def _window_up(self, now: float) -> bool:
        if self._window_ready is None or self._window_ready():
            return True
        waited = now - (self._t0 if self._t0 is not None else now)
        if waited >= SHOW_TIMEOUT_SEC:
            self._persist()
            self.outcome = OUTCOME_NOT_SHOWN
            self._abandon(self.outcome)
            return False
        if not self.waiting_logged and waited >= SHOW_WAIT_LOG_SEC:
            logger.warning("window not shown after %.0fs; still waiting", waited)
            self.waiting_logged = True
        return False

    def run(self, wait: Callable[[float], bool], tick: float = TICK_SEC) -> None:
        while True:
            try:
                if self.step() is not None:
                    return
            except Exception:  # noqa: BLE001
                logger.exception("window controller step failed")
            if wait(tick):
                return


def exit_code_for(outcome: str | None) -> int:
    if outcome == OUTCOME_NOT_SHOWN:
        return EXIT_NOT_SHOWN
    if outcome == OUTCOME_PARENT_GONE:
        return EXIT_PARENT_GONE
    return EXIT_CLOSED


def _setup_logging() -> None:
    root = logging.getLogger("comp_sdk")
    if any(getattr(h, "_comp_window_runner", False) for h in root.handlers):
        return
    stream = sys.stderr
    if stream is None:
        handler: logging.Handler = logging.NullHandler()
    else:
        try:
            stream.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    setattr(handler, "_comp_window_runner", True)
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def _hard_exit(code: int) -> None:
    try:
        logging.shutdown()
    except Exception:  # noqa: BLE001
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except Exception:  # noqa: BLE001
            pass
    os._exit(code)


def run(args: argparse.Namespace, *, webview: Any = None, stdin: Any = None) -> int:
    try:
        if webview is None:
            import webview  # noqa: PLC0415
        colors = read_token_colors()
        try:
            rects = screen_rects(webview.screens)
        except Exception:  # noqa: BLE001
            rects = []
        min_size = args.min_size or DEFAULT_MIN_SIZE
        frameless = bool(args.frameless)
        if args.background:
            colors = {**colors, "bg": args.background}
        geo = initial_geometry(
            load_state(args.state, min_size=min_size, sized=not frameless),
            args.width,
            args.height,
            rects,
            min_size=min_size,
            frameless=frameless,
        )
        store = StateStore(args.state, geo, min_size=min_size, remember_size=not frameless)
        view = ViewState(
            on_top=geo.on_top if geo.on_top is not None else bool(args.on_top),
            frameless=frameless,
        )
        bridge = Bridge(store, webview=webview)
        health = args.health or args.url

        webview.settings["ALLOW_DOWNLOADS"] = True
        kwargs: dict[str, Any] = dict(
            html=build_wait_html(args.title, args.icon, args.url, colors=colors, unresponsive=False),
            js_api=bridge,
            width=geo.width,
            height=geo.height,
            min_size=min_size,
            transparent=bool(args.transparent),
            background_color=colors["bg"],
            frameless=frameless,
            easy_drag=False,
            on_top=view.on_top,
        )
        if geo.x is not None and geo.y is not None:
            kwargs["x"], kwargs["y"] = geo.x, geo.y

        window = webview.create_window(args.title, **kwargs)
        bridge._window = window
        ops = WindowOps(window, store, view)
        bridge._ops = ops

        stop = threading.Event()
        ev = window.events

        def _on_loaded() -> None:
            try:
                window.evaluate_js(zoom_script(store.state.zoom))
            except Exception:  # noqa: BLE001
                pass
            if args.drag_region:
                try:
                    window.evaluate_js(drag_script(args.drag_region))
                except Exception:  # noqa: BLE001
                    pass

        ev.loaded += _on_loaded
        ev.moved += lambda x, y: store.moved(*to_dip(window, x, y))
        ev.resized += lambda w, h: store.resized(*to_dip(window, w, h))
        for name, fn in (
            ("minimized", lambda: store.minimized(True)),
            ("maximized", lambda: store.maximized(True)),
            ("restored", store.restored),
        ):
            e = getattr(ev, name, None)
            if e is not None:
                e += fn

        def _on_closing() -> None:
            store.flush()

        ev.closing += _on_closing

        def _on_closed() -> None:
            stop.set()
            if sys.stderr is not None:
                sys.stderr.write(WINDOW_CLOSED + "\n")
                sys.stderr.flush()

        ev.closed += _on_closed

        watch = parent_watcher(args.parent_pid) if args.parent_pid else None
        cmds = Commands()
        reader = start_command_reader(cmds, stdin)
        if watch is not None or reader is not None:
            def parent_alive() -> bool:
                return not cmds.eof and (watch is None or watch())
        else:
            parent_alive = None  # type: ignore[assignment]

        shown = getattr(ev, "shown", None)
        ctl = Controller(
            url=args.url,
            probe=lambda: http_probe(health),
            load_url=window.load_url,
            show_unresponsive=lambda: window.load_html(
                build_wait_html(args.title, args.icon, args.url, colors=colors, unresponsive=True)
            ),
            parent_alive=parent_alive,
            show_requested=cmds.take_show,
            close_requested=cmds.close_requested,
            bring_to_front_fn=ops.front,
            close_window=window.destroy,
            persist=store.flush,
            window_ready=getattr(shown, "is_set", None) if shown is not None else None,
            abandon=lambda outcome: _hard_exit(exit_code_for(outcome)),
        )
        webview.start(ctl.run, (stop.wait,))
        stop.set()
        store.flush()
        return exit_code_for(ctl.outcome)
    except Exception:  # noqa: BLE001
        logger.exception("window_runner crashed")
        return EXIT_ERROR


def main(argv: list[str] | None = None) -> None:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    _setup_logging()
    _hard_exit(run(args))


if __name__ == "__main__":
    main()
