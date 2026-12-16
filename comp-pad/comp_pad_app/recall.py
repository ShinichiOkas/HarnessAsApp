"""思い出す: 言葉が違っても、意味の近い過去のメモを見つける。

| 月 | 探し方 |
|---|---|
| 過去の月 | 意味（索引）。語の重なりでも別に探す |
| 当月 | 文字の一致（どれか 1 語）。書き足している間の月は索引に入れない |

索引は箱ごとに `<データ領域>/index/` に置き、使われた時に、増えた分と変わった分だけを足す。時間のかかる意味の
計算は裏で進め、まだの月は返りで知らせる。モデルが使えない時も、語の重なりと当月の分は返す。
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from comp_sdk import App, ToolRefused
from comp_sdk.embedding import LocalEmbedder
from comp_sdk.text_index import Hit, Item, TextIndex

from . import search as S
from .attachments import Attachments
from .reading import is_image

logger = logging.getLogger(__name__)

TOP_DEFAULT = 8
#: 検索の返事を待たせて、意味の計算を進める長さ。残りは裏で続ける
WAIT = 15.0
#: モデルは 1 かたまりの先頭 128 トークン（日本語で 180 字ほど）しか見ない
_CHUNK = {"target_chars": 120, "max_chars": 180}
_BREAK = re.compile(r"(?<=[。！？])(?=[^\n」』）])")
_KEY = "\n"


def terms_of(query: str) -> list[str]:
    """当月を探す語。1 文字の語は捨てる。それしか無ければ、全体を 1 語とする。"""
    terms = [t for t in re.split(r"[\s　、。，．,.]+", query.strip()) if len(t) >= 2]
    return terms or ([query.strip()] if query.strip() else [])


class Recall:
    def __init__(self, app: App, files: Attachments, *, now: Callable[[], datetime] = datetime.now) -> None:
        self._app = app
        self._files = files
        self._now = now
        self._embedder: LocalEmbedder | None = None
        self._indexes: dict[str, TextIndex] = {}
        self._working: dict[str, asyncio.Task[None]] = {}
        self._stopping = False
        app.on_stop(self._stop)

    # ------------------------------------------------------------ 探す
    async def search(self, doc_id: str, doc: dict[str, Any], query: str, *, start: str = "", end: str = "", top: int = TOP_DEFAULT) -> dict[str, Any]:
        if not query.strip() or len(query) > S.QUERY_MAX:
            return {"ok": False, "code": "bad_query", "message": f"思い出したいことを q に書いてください（{S.QUERY_MAX} 字まで）。"}
        if refused := S.bad_period(start, end):
            return refused
        this_month = self._now().strftime("%Y-%m")
        entries = {e["id"]: e for e in doc["entries"] if S.within(e["at"], start, end)}
        months = sorted({m for e in entries.values() if "0" <= (m := e["at"][:7]) < this_month})
        top = max(1, min(top, S.LIMIT_MAX))
        past, by_words, waiting, trouble = [], [], {}, ""
        if months:
            how = {"groups": months, "top_k": top * 4, "keep": lambda _month, key: key.split(_KEY)[0] in entries}
            try:
                index = await asyncio.to_thread(self._updated, doc_id, doc["entries"], months)
                by_words = self._results(await asyncio.to_thread(index.search, query, **how), entries, top)
                waiting = await self._compute(doc_id, index, months)
                past = self._results(await asyncio.to_thread(index.search_meaning, query, **how), entries, top)
            except Exception as exc:  # 当月の分と、語の重なりで見つけた分は返す
                trouble = str(exc) if isinstance(exc, ToolRefused) else f"意味検索でエラーが起きました（{type(exc).__name__}: {exc}）。"
                logger.warning("degraded: no search by meaning", exc_info=True)
        terms = terms_of(query)
        return {
            "ok": True, "q": query, "terms": terms, "current_month": this_month, "searched_months": months,
            "past": past, "past_by_words": by_words,
            "recent": await asyncio.to_thread(self._recent, list(entries.values()), terms, this_month),
            "not_ready_months": [{"month": m, "left": n} for m, n in sorted(waiting.items())],
            "meaning_error": trouble,
        }

    def _recent(self, entries: list[dict[str, Any]], terms: list[str], this_month: str) -> list[dict[str, Any]]:
        either = S.any_of(terms)
        found = []
        for e in reversed(entries):
            if e["at"][:7] < this_month:
                continue
            hits = S.hits_of(e, self._files, either)
            if hits or either.search(e["category"]):
                found.append(S.view(e, self._files, hits))
        return found[:S.LIMIT_MAX]

    def _results(self, hits: Iterable[Hit], entries: dict[str, dict[str, Any]], top: int) -> list[dict[str, Any]]:
        """1 件のメモは、一番近い所で 1 度だけ出す。"""
        found: dict[str, dict[str, Any]] = {}
        for hit in hits:
            entry_id, _, path = hit.key.partition(_KEY)
            if entry_id in found or entry_id not in entries:
                continue
            name = path.rsplit("/", 1)[-1]
            where = "text" if not path else "ocr" if is_image(self._files.place(path)) else "file_text"
            near = [{"where": where, "path": path, "filename": name, "snippet": " ".join(hit.text.split())}]
            found[entry_id] = {**S.view(entries[entry_id], self._files, near), "month": hit.group, "score": round(hit.score, 4)}
        return list(found.values())[:top]

    # ------------------------------------------------------------ 索引
    def _index(self, doc_id: str) -> TextIndex:
        if self._embedder is None:
            self._embedder = LocalEmbedder(self._app.data_dir / "models")
        if doc_id not in self._indexes:
            self._indexes[doc_id] = TextIndex(self._app.data_dir / "index" / f"{doc_id}.sqlite3", embedder=self._embedder, **_CHUNK)
        return self._indexes[doc_id]

    def _updated(self, doc_id: str, entries: list[dict[str, Any]], months: list[str]) -> TextIndex:
        """過去の月を、今の箱の中身にそろえた索引。月は丸ごとそろえ、期間では絞らない。"""
        index = self._index(doc_id)
        try:
            self._update(index, entries, months)
        except sqlite3.DatabaseError as exc:
            if isinstance(exc, sqlite3.OperationalError):
                raise
            logger.warning("degraded: making the broken index %s again (%s)", index.path, exc)
            index.close()
            index.path.unlink(missing_ok=True)
            self._update(index, entries, months)
        return index

    def _update(self, index: TextIndex, entries: list[dict[str, Any]], months: list[str]) -> None:
        items: dict[str, list[Item]] = {m: [] for m in months}
        for e in entries:
            if (group := items.get(e["at"][:7])) is not None:
                group += self._items(e)
        for month, group in items.items():
            index.update(month, group)

    def _items(self, e: dict[str, Any]) -> Iterable[Item]:
        """メモ 1 件を、本文（と添付の名前）・添付ごとの中身に分けて索引に入れる。"""
        lines = [e["text"]] * bool(e["text"])
        for a in e["attachments"]:
            lines.append(f"{a['label']}: {a['filename']}")
            if text := self._files.text(a["path"]):
                yield Item.of(f"{e['id']}{_KEY}{a['path']}", _broken_up(text))
        yield Item.of(e["id"], _broken_up("\n".join(lines)))

    async def _compute(self, doc_id: str, index: TextIndex, months: list[str]) -> dict[str, int]:
        """意味の計算を進め、`WAIT` の間に終わらなかった月と残りの数を返す。モデルが使えなければ `ToolRefused`。"""
        task = self._working.get(doc_id)
        if task is None or task.done():
            task = self._working[doc_id] = asyncio.create_task(asyncio.to_thread(self._embed_all, index, months))
        done, _ = await asyncio.wait({task}, timeout=WAIT)
        if done:
            task.result()
        return await asyncio.to_thread(index.without_vectors, months)

    def _embed_all(self, index: TextIndex, months: list[str]) -> None:
        while not self._stopping and index.embed_next(months):
            pass

    async def fetch_model(self) -> dict[str, Any]:
        """モデルをインターネットから取ってくる。人が押した時だけ。"""
        fetching = LocalEmbedder(self._app.data_dir / "models", download=True)
        await asyncio.to_thread(fetching.embed, ["確かめ"])
        return {"ok": True, "message": "意味検索が使えます。"}

    async def _stop(self) -> None:
        self._stopping = True
        await asyncio.gather(*self._working.values(), return_exceptions=True)
        for index in self._indexes.values():
            index.close()


def _broken_up(text: str) -> str:
    """長い行を文の終わりで折る。索引は行の途中では切らず、モデルは長いかたまりの先頭しか見ない。"""
    return "\n".join(_BREAK.sub("\n", line) if len(line) > _CHUNK["max_chars"] else line for line in text.split("\n"))
