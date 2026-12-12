"""Verify independence from legacy project naming, kit catalog integrity, and 100% offline UI assets."""
from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SDK_DIR = REPO_ROOT / "comp-sdk"
COMP_DIRS = sorted(p for p in REPO_ROOT.iterdir() if p.is_dir() and p.name.startswith("comp-"))

VENDOR_SKIP = {"marked.min.js", "vis-network.min.js", "katex.min.js", "katex.min.css"}
TEXT_SUFFIXES = {".py", ".js", ".css", ".html", ".json", ".md", ".toml"}


def _iter_source_files(*roots: Path):
    for root in roots:
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            if any(part in {"__pycache__", ".pytest_cache", "katex"} or part.endswith(".egg-info") for part in p.parts):
                continue
            if p.name in VENDOR_SKIP:
                continue
            if p.suffix.lower() in TEXT_SUFFIXES:
                yield p


def test_no_legacy_mnemo_references():
    offenders: list[str] = []
    pattern = re.compile(r"mnemo", re.IGNORECASE)
    for p in _iter_source_files(*COMP_DIRS):
        text = p.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line):
                rel = p.relative_to(REPO_ROOT)
                offenders.append(f"{rel}:{lineno}: {line.strip()[:120]}")
    assert not offenders, "Legacy 'mnemo' identifier found:\n" + "\n".join(offenders[:30])


def test_ui_assets_have_no_external_urls():
    assets_dir = SDK_DIR / "src" / "comp_sdk" / "assets"
    web_dirs = [d / "web" for d in COMP_DIRS if (d / "web").is_dir()]
    url_re = re.compile(r"https?://(?!127\.0\.0\.1|localhost|www\.w3\.org)", re.IGNORECASE)
    offenders: list[str] = []
    for p in _iter_source_files(assets_dir, *web_dirs):
        if p.suffix.lower() not in {".html", ".js", ".css"}:
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if url_re.search(line):
                rel = p.relative_to(REPO_ROOT)
                offenders.append(f"{rel}:{lineno}: {line.strip()[:120]}")
    assert not offenders, "External HTTP(S) URL found in offline UI assets:\n" + "\n".join(offenders)


def test_kit_catalog_files_exist():
    assets_dir = SDK_DIR / "src" / "comp_sdk" / "assets"
    catalog_path = assets_dir / "comp-kit.json"
    assert catalog_path.is_file(), "comp-kit.json is missing"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    groups = catalog.get("groups", {})
    assert {"base", "md", "canvas", "scribe"} <= set(groups.keys())
    for gname, g in groups.items():
        for key in ("inject", "files"):
            for rel in g.get(key, []):
                target = assets_dir / rel
                assert target.is_file(), f"Missing kit asset in group '{gname}' ({key}): {rel}"
