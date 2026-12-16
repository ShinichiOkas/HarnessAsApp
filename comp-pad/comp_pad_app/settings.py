"""人が画面で決める設定。データ領域の `settings.json` に置く。

| 鍵 | 意味 | 無い時 |
|---|---|---|
| `watch` | 撮ったスクリーンショットを自動で取り込むか | 取り込む |
| `watch_dir` | 見張るフォルダー（1 つか、並び） | `COMP_PAD_WATCH_DIR`、無ければ OS の保存先 |
| `ocr_engine` | 画像の文字の読み取り方法（vision・windows・ndl） | `COMP_PAD_OCR_ENGINE`、無ければ vision |
| `ndlocr_dir` | NDLOCR-Lite の置き場所 | `COMP_PAD_NDLOCR_DIR` |
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from comp_sdk.files import write_json

from .reading import OCR_ENGINES, OcrConfig

logger = logging.getLogger(__name__)

FILE = "settings.json"


class BadSetting(Exception):
    """文は画面に出す理由になる。"""


class Settings:
    def __init__(self, data_dir: Callable[[], Path], environ: Mapping[str, str]) -> None:
        self._data_dir = data_dir
        self._environ = environ

    def _load(self) -> dict[str, Any]:
        path = self._data_dir() / FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
            logger.warning("Ignoring %s: not a JSON object", path)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            logger.warning("Ignoring the unreadable %s (%s)", path, exc)
        return {}

    def watching(self) -> bool:
        return self._load().get("watch") is not False

    def watch_dirs(self) -> list[Path]:
        """人か環境変数が決めたフォルダー。決めていなければ空。"""
        return _folders(self._load().get("watch_dir")) or _folders(self._environ.get("COMP_PAD_WATCH_DIR"))

    def ocr(self) -> OcrConfig:
        data = self._load()
        return OcrConfig.from_settings({
            "ocr_engine": data.get("ocr_engine") or self._environ.get("COMP_PAD_OCR_ENGINE"),
            "ndlocr_dir": data.get("ndlocr_dir") or self._environ.get("COMP_PAD_NDLOCR_DIR"),
        })

    def view(self) -> dict[str, Any]:
        ocr = self.ocr()
        return {"watch": self.watching(), "watch_dir": [str(p) for p in _folders(self._load().get("watch_dir"))],
                "ocr_engine": ocr.engine, "ndlocr_dir": ocr.ndlocr_dir}

    def change(self, values: dict[str, Any]) -> None:
        """渡された鍵だけを変える。1 つでもおかしければ、どれも変えずに断る。"""
        new = {}
        for key, value in values.items():
            if key == "watch" and isinstance(value, bool):
                new[key] = value
            elif key == "watch_dir" and isinstance(value, list) and all(isinstance(v, str) for v in value):
                given = [v.strip() for v in value if v.strip()]
                if bad := [v for v in given if not Path(v).is_absolute()]:
                    raise BadSetting(f"フォルダーは、ドライブ名などから始まる完全な場所で書いてください: {'、'.join(bad)}")
                new[key] = given
            elif key == "ocr_engine" and value in OCR_ENGINES:
                new[key] = value
            elif key == "ndlocr_dir" and isinstance(value, str):
                new[key] = value.strip()
            else:
                raise BadSetting(f"設定できない値です: {key} = {value!r}")
        write_json(self._data_dir() / FILE, {**self._load(), **new})


def _folders(value: Any) -> list[Path]:
    """手で書かれた設定も受ける。使えない物は飛ばす。"""
    if value is None or value == "":
        return []
    found = []
    for v in value if isinstance(value, list) else [value]:
        if isinstance(v, str) and Path(v.strip()).is_absolute():
            found.append(Path(v.strip()))
        elif v not in (None, "") and not (isinstance(v, str) and not v.strip()):
            logger.warning("Ignoring the watch folder %r: not a full path", v)
    return found
