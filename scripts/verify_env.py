"""scripts/verify_env.py - Self-check after install.bat completes.

Verifies:
1. Running interpreter lives inside this checkout's venv.
2. `comp_sdk` imports cleanly and points to `<repo>/comp-sdk/src/comp_sdk`.
3. Every `comp-*/comp_app.json` entry module imports cleanly and points inside `<repo>/comp-*`.
4. Required third-party dependencies (`mcp`, `uvicorn`, `starlette`, `httpx`, `pytest`) import cleanly.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path


def _norm(p: Path) -> str:
    return os.path.normcase(str(p.resolve()))


def _inside(child: Path, parent: Path) -> bool:
    c = _norm(child)
    p = _norm(parent)
    return c == p or c.startswith(p + os.sep)


def main() -> int:
    repo = Path(__file__).resolve().parent.parent
    venv_dir = repo / "venv"
    exe = Path(sys.executable)
    if not _inside(exe, venv_dir):
        print(f"  [ERROR] Python executable {exe} is NOT inside {venv_dir}")
        return 1

    for mod_name in ("mcp", "uvicorn", "starlette", "httpx", "pytest"):
        try:
            importlib.import_module(mod_name)
        except Exception as exc:  # noqa: BLE001
            print(f"  [ERROR] Required dependency '{mod_name}' failed to import: {exc}")
            return 1

    try:
        sdk = importlib.import_module("comp_sdk")
    except Exception as exc:  # noqa: BLE001
        print(f"  [ERROR] Failed to import comp_sdk: {exc}")
        return 1

    sdk_file = Path(getattr(sdk, "__file__", ""))
    expected_sdk = repo / "comp-sdk"
    if not sdk_file.is_file() or not _inside(sdk_file, expected_sdk):
        print(f"  [ERROR] comp_sdk resolved to {sdk_file}, expected inside {expected_sdk}")
        return 1

    apps_checked = []
    for sub in sorted(repo.iterdir()):
        if not sub.is_dir() or not sub.name.startswith("comp-") or sub.name == "comp-sdk":
            continue
        manifest_path = sub / "comp_app.json"
        if not manifest_path.is_file():
            print(f"  [ERROR] Companion folder {sub.name} is missing comp_app.json")
            return 1
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entry = manifest.get("entry")
        if not entry:
            print(f"  [ERROR] {manifest_path} is missing 'entry'")
            return 1
        try:
            mod = importlib.import_module(entry)
        except Exception as exc:  # noqa: BLE001
            print(f"  [ERROR] Companion '{sub.name}' entry '{entry}' failed to import: {exc}")
            return 1
        mod_file = Path(getattr(mod, "__file__", ""))
        if not mod_file.is_file() or not _inside(mod_file, sub):
            print(f"  [ERROR] {entry} resolved to {mod_file}, expected inside {sub}")
            return 1
        apps_checked.append(sub.name)

    try:
        importlib.import_module("webview")
        gui_mode = "pywebview (native window)"
    except Exception:  # noqa: BLE001
        gui_mode = "browser fallback (pywebview not installed)"

    print(f"  Verified venv: {exe}")
    print(f"  Verified comp_sdk: {sdk_file.parent}")
    print(f"  Verified companion apps ({len(apps_checked)}): {', '.join(apps_checked) or 'none'}")
    print(f"  GUI backend: {gui_mode}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
