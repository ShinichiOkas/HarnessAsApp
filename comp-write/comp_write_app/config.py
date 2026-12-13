"""comp-write のパス解決と設定管理（作業データ・画像ディレクトリ・`image_max_edge`）。

`build_app()` が `configure(lambda: app.data_dir)` で置き場の引き方を渡す。
引くのは最初に使うとき（`--help` で置き場を作らないため）。
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path

__all__ = [
    "DEFAULT_IMAGE_MAX_EDGE",
    "configure",
    "get_write_dir",
    "get_images_dir",
    "get_settings_path",
    "load_image_max_edge",
    "save_image_max_edge",
]

logger = logging.getLogger("comp_write.config")

DEFAULT_IMAGE_MAX_EDGE = 1600
_SETTINGS_FILENAME = "settings.json"
_data_dir: Callable[[], Path] | None = None


def configure(data_dir: Callable[[], Path]) -> None:
    """作業データの置き場の引き方を渡す（`build_app()` が `app.data_dir` を渡す）。"""
    global _data_dir
    _data_dir = data_dir


def get_write_dir() -> Path:
    """comp-write 作業データのルート（`app.data_dir`）。"""
    if _data_dir is None:
        raise RuntimeError("comp_write_app.config.configure() has not been called (build the app first)")
    p = Path(_data_dir())
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_images_dir() -> Path:
    """貼り付け画像の保存先（`<data_dir>/images/`）。"""
    p = get_write_dir() / "images"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_settings_path() -> Path:
    """アプリ設定ファイル（`<data_dir>/settings.json`）。"""
    return get_write_dir() / _SETTINGS_FILENAME


def _parse_max_edge(raw: object) -> int:
    if raw is None or isinstance(raw, bool):
        return DEFAULT_IMAGE_MAX_EDGE
    try:
        value = int(str(raw).strip())
    except ValueError:
        return DEFAULT_IMAGE_MAX_EDGE
    return value if value > 0 else DEFAULT_IMAGE_MAX_EDGE


def load_image_max_edge() -> int:
    """設定ファイルから `image_max_edge` を読む。無ければ既定値（1600）。"""
    path = get_settings_path()
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "image_max_edge" in data:
                return _parse_max_edge(data["image_max_edge"])
    except (OSError, ValueError) as exc:
        logger.warning("settings.json を読めません (%s); 既定値 %d を使います", exc, DEFAULT_IMAGE_MAX_EDGE)
    return DEFAULT_IMAGE_MAX_EDGE


def save_image_max_edge(value: int) -> int:
    """`image_max_edge` を検証して設定ファイルへ原子的に保存し、確定値を返す。"""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("image_max_edge は正の整数で指定してください")
    path = get_settings_path()
    current: dict[str, object] = {}
    try:
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                current = loaded
    except (OSError, ValueError):
        current = {}
    current["image_max_edge"] = value
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return value
