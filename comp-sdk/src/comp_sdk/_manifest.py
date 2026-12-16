"""Manifest (`comp_app.json`) discovery, parsing, and validation."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._types import MANIFEST_FORMAT, SCRIBE_LAYOUTS, DefinitionError

MANIFEST_NAME = "comp_app.json"
FORMAT = MANIFEST_FORMAT

ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,47}\Z")
TOOL_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}\Z")
KIT_GROUP_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")
BACKGROUND_RE = re.compile(r"^#[0-9A-Fa-f]{6}\Z")

REQUIRED_KEYS: tuple[str, ...] = ("format", "id", "label", "version", "entry")
UI_KEYS = frozenset({"kit", "scribe", "window"})
UI_SCRIBE_KEYS = frozenset({"layout", "panels"})
SCRIBE_PANELS: tuple[str, ...] = ("open", "folded")
WINDOW_KEYS = frozenset(
    {"width", "height", "frameless", "transparent", "background", "on_top", "min_size", "drag_region"}
)

DEFAULT_WINDOW_WIDTH = 1200
DEFAULT_WINDOW_HEIGHT = 800
DEFAULT_MIN_SIZE: tuple[int, int] = (320, 240)
WINDOW_MIN, WINDOW_MAX = 200, 8192
MIN_SIZE_MIN, MIN_SIZE_MAX = 100, 8192
DRAG_REGION_MAX = 200
SUMMARY_MAX = 240

_PRE = r"(?:[-_\.]?(alpha|beta|preview|pre|a|b|c|rc)[-_\.]?[0-9]*)?"
_POST = r"(?:(?:-[0-9]+)|(?:[-_\.]?(post|rev|r)[-_\.]?[0-9]*))?"
_DEV = r"(?:[-_\.]?dev[-_\.]?[0-9]*)?"
_LOCAL = r"(?:\+[a-z0-9]+(?:[-_\.][a-z0-9]+)*)?"
_EPOCH = r"v?(?:[0-9]+!)?"
_SPECIFIER_RE = re.compile(
    r"\s*(?:"
    r"(?:===\s*[^\s;)]+)"
    r"|(?:(?:==|!=)\s*" + _EPOCH + r"[0-9]+(?:\.[0-9]+)*(?:\.\*|" + _PRE + _POST + _DEV + _LOCAL + r")?)"
    r"|(?:~=\s*" + _EPOCH + r"[0-9]+(?:\.[0-9]+)+" + _PRE + _POST + _DEV + r")"
    r"|(?:(?:<=|>=|<|>)\s*" + _EPOCH + r"[0-9]+(?:\.[0-9]+)*" + _PRE + _POST + _DEV + r")"
    r")\s*",
    re.IGNORECASE,
)


class ManifestError(DefinitionError):
    """Raised when `comp_app.json` is missing, unreadable, or violates schema rules."""

    def __init__(self, message: str, key: str | None = None) -> None:
        super().__init__(message)
        self.key = key


def specifier_error(spec: str) -> str | None:
    """Validate PEP 440 version specifier string without external dependencies."""
    for part in spec.split(","):
        piece = part.strip()
        if piece and not _SPECIFIER_RE.fullmatch(piece):
            return (
                f"{piece!r} is not a valid PEP 440 version specifier "
                '(expected an operator and version, e.g. ">=3.11")'
            )
    return None


@dataclass(frozen=True)
class Manifest:
    root: Path
    id: str
    label: str
    version: str
    entry: str
    tool_prefix: str
    icon: str = ""
    summary: str = ""
    requires_python: str = ""
    ui_kit: tuple[str, ...] = ()
    ui_scribe_layout: str = ""
    ui_scribe_panels: str = "open"
    window_width: int = DEFAULT_WINDOW_WIDTH
    window_height: int = DEFAULT_WINDOW_HEIGHT
    window_frameless: bool = False
    window_transparent: bool = False
    window_background: str | None = None
    window_on_top: bool = False
    window_min_size: tuple[int, int] = DEFAULT_MIN_SIZE
    window_drag_region: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def ui(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kit": self.ui_kit,
            "window": {
                "width": self.window_width,
                "height": self.window_height,
                "frameless": self.window_frameless,
                "on_top": self.window_on_top,
                "min_size": self.window_min_size,
            },
        }
        if self.ui_scribe_layout:
            out["scribe"] = {"layout": self.ui_scribe_layout, "panels": self.ui_scribe_panels}
        return out


def _validate_window(win: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "width": DEFAULT_WINDOW_WIDTH,
        "height": DEFAULT_WINDOW_HEIGHT,
        "frameless": False,
        "transparent": False,
        "background": None,
        "on_top": False,
        "min_size": DEFAULT_MIN_SIZE,
        "drag_region": None,
    }
    if win is None:
        return out
    if not isinstance(win, dict):
        raise ManifestError("ui.window must be a JSON object", "ui")
    unknown = set(win) - WINDOW_KEYS
    if unknown:
        raise ManifestError(f"ui.window: unknown key(s) {sorted(unknown)}", "ui")

    for k in ("width", "height"):
        if k in win and win[k] is not None:
            v = win[k]
            if isinstance(v, bool) or not isinstance(v, int) or not (WINDOW_MIN <= v <= WINDOW_MAX):
                raise ManifestError(f"ui.window.{k} must be an integer {WINDOW_MIN}..{WINDOW_MAX}", "ui")
            out[k] = v

    for k in ("frameless", "transparent", "on_top"):
        if k in win:
            if not isinstance(win[k], bool):
                raise ManifestError(f"ui.window.{k} must be a boolean", "ui")
            out[k] = win[k]

    if "background" in win and win["background"] is not None:
        bg = win["background"]
        if not isinstance(bg, str) or not BACKGROUND_RE.match(bg):
            raise ManifestError('ui.window.background must be a hex color like "#rrggbb"', "ui")
        out["background"] = bg

    if "min_size" in win and win["min_size"] is not None:
        ms = win["min_size"]
        if (
            not isinstance(ms, (list, tuple))
            or len(ms) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) and MIN_SIZE_MIN <= v <= MIN_SIZE_MAX for v in ms)
        ):
            raise ManifestError(
                f"ui.window.min_size must be [width, height] with integers {MIN_SIZE_MIN}..{MIN_SIZE_MAX}",
                "ui",
            )
        if ms[0] > out["width"] or ms[1] > out["height"]:
            raise ManifestError("ui.window.min_size must not exceed ui.window.width / height", "ui")
        out["min_size"] = (int(ms[0]), int(ms[1]))
    else:
        mw = min(DEFAULT_MIN_SIZE[0], out["width"])
        mh = min(DEFAULT_MIN_SIZE[1], out["height"])
        out["min_size"] = (mw, mh)

    if "drag_region" in win and win["drag_region"] is not None:
        dr = win["drag_region"]
        if not isinstance(dr, str) or not dr.strip() or len(dr) > DRAG_REGION_MAX:
            raise ManifestError(f"ui.window.drag_region must be a CSS selector of 1..{DRAG_REGION_MAX} chars", "ui")
        out["drag_region"] = dr

    if out["transparent"] and not out["frameless"]:
        raise ManifestError("ui.window.transparent requires ui.window.frameless: true", "ui")
    if out["drag_region"] is not None and not out["frameless"]:
        raise ManifestError("ui.window.drag_region requires ui.window.frameless: true", "ui")
    return out


def _validate_ui(ui: Any) -> tuple[tuple[str, ...], str, str, dict[str, Any]]:
    if ui is None:
        return (), "", "open", _validate_window(None)
    if not isinstance(ui, dict):
        raise ManifestError("ui must be a JSON object", "ui")
    unknown = set(ui) - UI_KEYS
    if unknown:
        raise ManifestError(f"ui: unknown key(s) {sorted(unknown)}", "ui")

    kit_raw = ui.get("kit", [])
    if (
        not isinstance(kit_raw, list)
        or not all(isinstance(g, str) and KIT_GROUP_RE.match(g) for g in kit_raw)
        or len(set(kit_raw)) != len(kit_raw)
    ):
        raise ManifestError('ui.kit must be a list of distinct group names (e.g. ["scribe", "canvas"])', "ui")
    kit = tuple(g for g in kit_raw if g != "base")

    scribe_layout, scribe_panels = "", "open"
    if "scribe" in ui and ui["scribe"] is not None:
        sc = ui["scribe"]
        if not isinstance(sc, dict):
            raise ManifestError('ui.scribe must be an object like {"layout": "canvas"}', "ui")
        unknown_sc = set(sc) - UI_SCRIBE_KEYS
        if unknown_sc:
            raise ManifestError(f"ui.scribe: unknown key(s) {sorted(unknown_sc)}", "ui")
        layout = sc.get("layout")
        if layout not in SCRIBE_LAYOUTS:
            raise ManifestError(f"ui.scribe.layout must be one of {list(SCRIBE_LAYOUTS)}", "ui")
        scribe_layout = str(layout)
        scribe_panels = sc.get("panels", "open")
        if scribe_panels not in SCRIBE_PANELS:
            raise ManifestError(f"ui.scribe.panels must be one of {list(SCRIBE_PANELS)}", "ui")
        if scribe_panels == "folded" and scribe_layout != "document":
            raise ManifestError('ui.scribe.panels: "folded" requires ui.scribe.layout: "document"', "ui")

    win = _validate_window(ui.get("window"))
    return kit, scribe_layout, scribe_panels, win


def validate_manifest(data: Any, root: Path) -> Manifest:
    """Validate a parsed JSON object and construct a `Manifest`."""
    if not isinstance(data, dict):
        raise ManifestError("manifest must be a JSON object")
    for key in REQUIRED_KEYS:
        if key not in data:
            raise ManifestError(f"missing required key: {key}", key)
    if data["format"] != FORMAT:
        raise ManifestError(f"format must be {FORMAT!r}, got {data['format']!r}", "format")

    mid = data["id"]
    if not isinstance(mid, str) or not ID_RE.match(mid):
        raise ManifestError("id must match ^[a-z][a-z0-9-]{0,47}$", "id")

    for key in ("label", "version", "entry"):
        val = data[key]
        if not isinstance(val, str) or not val.strip():
            raise ManifestError(f"{key} must be a non-empty string", key)

    prefix = data.get("tool_prefix")
    if prefix is None:
        prefix = mid.replace("-", "_")
    if not isinstance(prefix, str) or not TOOL_PREFIX_RE.match(prefix):
        raise ManifestError("tool_prefix must match ^[a-z][a-z0-9_]{0,47}$", "tool_prefix")

    icon = data.get("icon", "")
    if not isinstance(icon, str):
        raise ManifestError("icon must be a string", "icon")

    summary = data.get("summary", "")
    if not isinstance(summary, str) or "\n" in summary or len(summary) > SUMMARY_MAX:
        raise ManifestError(f"summary must be a single-line string up to {SUMMARY_MAX} chars", "summary")

    req_py = data.get("requires_python", "")
    if req_py is not None:
        if not isinstance(req_py, str):
            raise ManifestError("requires_python must be a string", "requires_python")
        if req_py.strip():
            err = specifier_error(req_py)
            if err:
                raise ManifestError(f"requires_python: {err}", "requires_python")
    else:
        req_py = ""

    kit, scribe_layout, scribe_panels, win = _validate_ui(data.get("ui"))

    return Manifest(
        root=Path(root).resolve(),
        id=mid,
        label=data["label"].strip(),
        version=data["version"].strip(),
        entry=data["entry"].strip(),
        tool_prefix=prefix,
        icon=icon,
        summary=summary,
        requires_python=req_py.strip(),
        ui_kit=kit,
        ui_scribe_layout=scribe_layout,
        ui_scribe_panels=scribe_panels,
        window_width=win["width"],
        window_height=win["height"],
        window_frameless=win["frameless"],
        window_transparent=win["transparent"],
        window_background=win["background"],
        window_on_top=win["on_top"],
        window_min_size=win["min_size"],
        window_drag_region=win["drag_region"],
        raw=dict(data),
    )


def load_manifest(root: Path) -> Manifest:
    path = Path(root) / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ManifestError(f"{MANIFEST_NAME} not found in {root}") from None
    except json.JSONDecodeError as exc:
        raise ManifestError(f"{MANIFEST_NAME} is not valid JSON: {exc}") from None
    return validate_manifest(data, Path(root).resolve())


def find_root(start: Path) -> Path:
    """Walk upwards from `start` until `comp_app.json` is found."""
    p = Path(start).resolve()
    if p.is_file():
        p = p.parent
    for d in (p, *p.parents):
        if (d / MANIFEST_NAME).is_file():
            return d
    raise ManifestError(f"{MANIFEST_NAME} not found in or above {start}")
