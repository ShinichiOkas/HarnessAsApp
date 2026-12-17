"""scripts/verify_env.py - Self-check after install.bat completes.

Verifies:
1. Running interpreter lives inside this checkout's venv.
2. `comp_sdk` imports cleanly and points to `<repo>/comp-sdk/src/comp_sdk`.
3. Every `comp-*/comp_app.json` entry module imports cleanly and points inside `<repo>/comp-*`.
4. Required third-party dependencies (`mcp`, `uvicorn`, `starlette`, `httpx`, `pytest`) import cleanly.
5. Everything the `pyproject.toml` files declare, extras included, is installed in a fitting version. `pip check`
   does not see a missing extra, so this is worked out here.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import tomllib
from importlib.metadata import distributions
from pathlib import Path


def _norm(p: Path) -> str:
    return os.path.normcase(str(p.resolve()))


def _inside(child: Path, parent: Path) -> bool:
    c = _norm(child)
    p = _norm(parent)
    return c == p or c.startswith(p + os.sep)


def missing_dependencies(repo: Path, site: list[str] | None = None) -> list[str]:
    """What is declared in this checkout but not installed, or not in a fitting version.

    Our own projects are read from `pyproject.toml`: their installed metadata is as old as their last install.
    `site` lists the folders to look for installed packages in (by default, those of this interpreter).
    """
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    installed = {}
    for dist in distributions(path=sys.path if site is None else site):
        if name := dist.metadata.get("Name"):  # an interrupted uninstall leaves nameless remains
            installed.setdefault(canonicalize_name(name), dist)
    ours = {}
    for file in [repo / "pyproject.toml", *sorted(repo.glob("comp-*/pyproject.toml"))]:
        project = tomllib.loads(file.read_text(encoding="utf-8"))["project"]
        ours[canonicalize_name(project["name"])] = project

    problems: list[str] = []
    todo = []
    for name, project in ours.items():
        extra = "[dev]" if "dev" in project.get("optional-dependencies", {}) else ""
        todo.append((Requirement(name + extra), "this checkout"))
    seen = set()
    while todo:
        wanted, by = todo.pop()
        name = canonicalize_name(wanted.name)
        if (str(wanted), by) in seen:
            continue
        seen.add((str(wanted), by))
        dist = installed.get(name)
        if dist is None:
            problems.append(f"{wanted} (needed by {by}) is not installed")
            continue
        if not wanted.specifier.contains(dist.version, prereleases=True):
            problems.append(f"{wanted} (needed by {by}) is not met by the installed {name} {dist.version}")
        asked = {canonicalize_name(e) for e in wanted.extras}
        if name in ours:
            extras = {canonicalize_name(k): v for k, v in ours[name].get("optional-dependencies", {}).items()}
            lines = [*ours[name].get("dependencies", []), *(line for e in asked for line in extras.get(e, []))]
        else:
            extras = {canonicalize_name(e) for e in dist.metadata.get_all("Provides-Extra") or []}
            lines = dist.requires or []
        problems += [f"{name} {dist.version} has no extra '{e}' (asked for by {by})" for e in asked if e not in extras]
        todo += [(need, name) for need in map(Requirement, lines)
                 if need.marker is None or any(need.marker.evaluate({"extra": e}) for e in ["", *asked])]
    return sorted(set(problems))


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

    if problems := missing_dependencies(repo):
        for problem in problems:
            print(f"  [ERROR] {problem}")
        print("  [ERROR] Run install.bat (or install.bat comp-<name> for one app) and read its pip output.")
        return 1

    try:
        importlib.import_module("webview")
        gui_mode = "pywebview (native window)"
    except Exception:  # noqa: BLE001
        gui_mode = "browser fallback (pywebview not installed)"

    print(f"  Verified venv: {exe}")
    print(f"  Verified comp_sdk: {sdk_file.parent}")
    print(f"  Verified companion apps ({len(apps_checked)}): {', '.join(apps_checked) or 'none'}")
    print("  Verified declared dependencies, extras included")
    print(f"  GUI backend: {gui_mode}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
