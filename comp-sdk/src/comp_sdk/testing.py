"""Lightweight testing helpers for `comp-sdk` and companion apps."""
from __future__ import annotations

import os
import re
from pathlib import Path

from ._types import CSRF_META_NAME

_CSRF_META_RE = re.compile(
    rf'<meta\s+name=["\']{re.escape(CSRF_META_NAME)}["\']\s+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)


def extract_csrf_token(html_text: str) -> str | None:
    """Extract the injected CSRF token from an HTML page."""
    m = _CSRF_META_RE.search(html_text)
    return m.group(1) if m else None


def make_test_env(
    tmp_path: str | os.PathLike[str],
    *,
    workspace: str | os.PathLike[str] | None = None,
    ui: str = "headless",
) -> dict[str, str]:
    """Return an isolated environment dict that never touches `~/.comp-apps/`."""
    env = dict(os.environ)
    env["COMP_APP_HOME"] = str(Path(tmp_path).resolve() / "comp-home")
    env.pop("COMP_APP_DATA_DIR", None)
    env["COMP_APP_UI"] = ui
    if workspace is not None:
        env["COMP_APP_WORKSPACE"] = str(Path(workspace).resolve())
    else:
        env.pop("COMP_APP_WORKSPACE", None)
    return env
