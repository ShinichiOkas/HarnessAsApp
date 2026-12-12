"""試しの結果と書き込み待ちを `data_dir/results.json` に残す（窓を閉じても、Excel が開いたまま待っていた分を失わない）。

鍵はブックのパスとシート。起こし直したとき、状態（state.json）の book・sheet が同じで、ブックが在るときだけ戻す。
保存は書くたびに全部書き直さない: 前の保存から `interval` 秒（既定 1 秒）以内なら間引き、変化（件数の署名）が無ければ書かない。
`force=True`（人のセル直し・流し終わり・ブックやシートの切り替え）だけは間引かない。書き込みは一時ファイル → 置き換え。
ブックへ書けたセルは `pending_writes` から外れているので、保存にも残らない。
"""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

FORMAT = "comp-sheet-results/1"
FILE_NAME = "results.json"
DEFAULT_INTERVAL = 1.0


class Persister:
    def __init__(self, path: Path, logger: Any = None, interval: float = DEFAULT_INTERVAL,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.path = Path(path)
        self.logger = logger
        self.interval = interval
        self.clock = clock
        self._last_at: float | None = None
        self._last_sig: tuple | None = None
        self.writes = 0  # 実際に書いた回数（試験が間引きを数える）

    @staticmethod
    def _sig(book: str, sheet: str, results: dict, kind: dict, pending: dict) -> tuple:
        return (book, sheet, len(results), len(pending), tuple(sorted(Counter(kind.values()).items())))

    def tick(self, book: str, sheet: str, results: dict, kind: dict, pending: dict, force: bool = False) -> bool:
        """必要なら保存する（書いたら True）。間引き: 前の保存から interval 秒以内かつ force でなければ何もしない。"""
        now = self.clock()
        if not force and self._last_at is not None and now - self._last_at < self.interval:
            return False
        sig = self._sig(book, sheet, results, kind, pending)
        if not force and sig == self._last_sig:
            return False
        data = None
        for _ in range(3):  # 流しの途中でほかのスレッドが辞書を足すと写しの途中で落ちる。取り直す
            try:
                data = {"format": FORMAT, "book": book, "sheet": sheet,
                        "results": {k: dict(v) for k, v in list(results.items())},
                        "result_kind": dict(list(kind.items())), "pending_writes": dict(list(pending.items()))}
                break
            except RuntimeError:
                continue
        if data is None:
            return False  # 次の tick が拾う
        try:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            if self.logger:
                self.logger.exception("results.json を書けません（結果は窓を閉じると失われます）")
            return False
        self._last_at, self._last_sig = now, sig
        self.writes += 1
        return True

    def load(self, book: str, sheet: str) -> dict | None:
        """同じブック・シートの保存だけ返す。無い・壊れている・別のブック・ブックが無い、なら None（理由はログ）。"""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except Exception:  # noqa: BLE001
            if self.logger:
                self.logger.exception("results.json を読めません（結果は戻しません）")
            return None
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            if self.logger:
                self.logger.warning("results.json の形式が違います（結果は戻しません）")
            return None
        if not book or data.get("book") != book or data.get("sheet") != sheet:
            if self.logger:
                self.logger.info("results.json は別のブック・シート（%s / %s）の分なので戻しません",
                                 Path(str(data.get("book"))).name, data.get("sheet"))
            return None
        if not Path(book).is_file():
            if self.logger:
                self.logger.warning("results.json のブックがありません: %s（結果は戻しません）", book)
            return None
        res = data.get("results")
        kind = data.get("result_kind")
        pend = data.get("pending_writes")
        if not (isinstance(res, dict) and isinstance(kind, dict) and isinstance(pend, dict)):
            if self.logger:
                self.logger.warning("results.json の中身が壊れています（結果は戻しません）")
            return None
        return {"results": {str(k): {str(c): str(v) for c, v in d.items()} for k, d in res.items() if isinstance(d, dict)},
                "result_kind": {str(k): str(v) for k, v in kind.items()},
                "pending_writes": {str(k): str(v) for k, v in pend.items()}}


# ---- Sheet（app.py）との糊。Sheet は results / result_kind / pending_writes / state / app を持つ。
def persister(s: Any) -> Persister:
    p = getattr(s, "_persister", None)
    if p is None:
        p = Persister(s.app.data_dir / FILE_NAME, logger=s.app.logger)
        s._persister = p
    return p


def tick(s: Any, force: bool = False) -> bool:
    return persister(s).tick(s.state.get("book", ""), s.state.get("sheet", ""),
                             s.results, s.result_kind, s.pending_writes, force=force)


def restore(s: Any) -> int:
    """起動時: 状態と同じブック・シートなら結果と書き込み待ちを戻す。戻した件数（セル数 + 行数）。"""
    got = persister(s).load(s.state.get("book", ""), s.state.get("sheet", ""))
    if not got:
        return 0
    s.results.update(got["results"])
    s.result_kind.update(got["result_kind"])
    s.pending_writes.update(got["pending_writes"])
    s.app.logger.info("restored %d rows of results and %d pending cells from %s",
                      len(got["results"]), len(got["pending_writes"]), FILE_NAME)
    return len(got["results"]) + len(got["pending_writes"])
