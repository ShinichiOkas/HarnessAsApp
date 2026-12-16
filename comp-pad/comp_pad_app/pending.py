"""取り込み待ち: 届いたが、まだどのメモにも添えていない添付。

1 件ずつ `<データ領域>/pending/` に書くので、途中で落ちても次の起動で戻る。メモにする時は
`take`（一覧から外す。ファイルは残す）→ 盤に書く → `commit`（ファイルを消す）か `release`（一覧に戻す）の順。
間で落ちると二重になることはあっても、失うことは無い。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from comp_sdk.files import write_json

logger = logging.getLogger(__name__)

FOLDER = "pending"
TTL = timedelta(minutes=5)


@dataclass(frozen=True)
class Item:
    label: str
    filename: str
    path: str
    detected_at: str
    expires_at: str
    converting: bool = True

    def attachment(self) -> dict[str, str]:
        """盤に残す形。"""
        return {"label": self.label, "filename": self.filename, "path": self.path}


class Pending:
    """イベントループの上だけで使う。"""

    def __init__(self, data_dir: Callable[[], Path]) -> None:
        self._data_dir = data_dir
        self._items: dict[str, Item] = {}
        self._taken: dict[str, Item] = {}

    def _file(self, path: str) -> Path:
        return self._data_dir() / FOLDER / (hashlib.sha1(path.encode("utf-8")).hexdigest()[:20] + ".json")

    def _save(self, item: Item) -> None:
        try:
            write_json(self._file(item.path), asdict(item))
        except OSError as exc:
            logger.warning("Pending %s is only in memory (%s); it is lost if the app is killed", item.filename, exc)

    def _forget(self, item: Item) -> None:
        try:
            self._file(item.path).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not remove the pending file of %s (%s); it may come back at the next start", item.filename, exc)

    def restore(self) -> list[Item]:
        """前の起動の残りを一覧に戻す。読めないファイルは消さずに飛ばす。"""
        found = []
        for p in (self._data_dir() / FOLDER).glob("*.json"):
            try:
                item = Item(**json.loads(p.read_text(encoding="utf-8")))
                datetime.fromisoformat(item.expires_at)
            except (OSError, ValueError, TypeError) as exc:
                logger.warning("Skipped the unreadable pending file %s (%s)", p.name, exc)
                continue
            found.append(item)
        found.sort(key=lambda i: i.detected_at)
        self._items.update((i.path, i) for i in found)
        return found

    def items(self) -> list[Item]:
        return list(self._items.values())

    def add(self, label: str, filename: str, path: str, when: datetime) -> Item:
        item = Item(label, filename, path, when.isoformat(timespec="seconds"), (when + TTL).isoformat(timespec="seconds"))
        self._items[path] = item
        self._save(item)
        return item

    def converted(self, path: str) -> None:
        """読み取りが終わった（成否は問わない）。もうメモになっていれば何もしない。"""
        item = self._items.get(path)
        if item is not None:
            self._items[path] = replace(item, converting=False)
            self._save(self._items[path])

    def remove(self, path: str) -> bool:
        item = self._items.pop(path, None)
        if item is not None:
            self._forget(item)
        return item is not None

    def take(self, *, expired_at: datetime | None = None) -> list[Item]:
        """全部か、その時刻に期限の切れた物だけを一覧から外す。"""
        out = [i for i in self._items.values() if expired_at is None or datetime.fromisoformat(i.expires_at) <= expired_at]
        for item in out:
            self._taken[item.path] = self._items.pop(item.path)
        return out

    def commit(self, items: list[Item]) -> None:
        for item in items:
            self._taken.pop(item.path, None)
            self._forget(item)

    def release(self, items: list[Item]) -> None:
        back = {i.path: i for i in items if self._taken.pop(i.path, None) is not None}
        self._items = {**back, **self._items}
