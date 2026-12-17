"""Searching by meaning with `comp_sdk.text_index`, as a box of dated memos needs it. The real model is not run here."""
from __future__ import annotations

import shutil
import sqlite3
import sys
import types
from pathlib import Path

import pytest

from comp_sdk import ToolRefused
from comp_sdk.embedding import LocalEmbedder
from comp_sdk.text_index import Item, TextIndex

#: The words of one row mean the same to the stand-in model.
MEANINGS = [("車", "自動車", "ドライブ"), ("食事", "ランチ", "定食"), ("予算", "費用", "お金")]


class StandIn:
    name = "stand-in"

    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed(self, texts):
        self.texts += texts
        return [[7.0 * any(word in text for word in row) for row in MEANINGS] + [1.0] for text in texts]

    def taken(self) -> list[str]:
        texts, self.texts = self.texts, []
        return texts


def memo(memo_id: str, at: str, text: str) -> dict:
    return {"id": memo_id, "at": at, "text": text}


BOX = [
    memo("m1", "2026-10-03T09:00:00+09:00", "自動車の点検を予約した"),
    memo("m2", "2026-10-09T12:00:00+09:00", "駅前の定食がおいしい"),
    memo("m3", "2026-11-20T18:00:00+09:00", "来期の費用を見積もる"),
    memo("m4", "2026-12-01T08:00:00+09:00", "車のタイヤ交換"),
]


class MemoSearch:
    """What an app adds on top: months are the groups, past ones are indexed, the current one is matched by letters."""

    def __init__(self, path, embedder) -> None:
        self.index = TextIndex(path, target_chars=40, embedder=embedder)

    def refresh(self, box: list[dict], this_month: str) -> list[str]:
        months = sorted({m["at"][:7] for m in box if m["at"][:7] < this_month})
        for month in months:
            self.index.update(month, [Item.of(m["id"], m["text"]) for m in box if m["at"].startswith(month)])
        while self.index.embed_next(months, limit=2):
            pass
        return months

    def search(self, box: list[dict], query: str, this_month: str, top_k: int = 1) -> tuple[list[str], list[str]]:
        months = sorted({m["at"][:7] for m in box if m["at"][:7] < this_month})
        past = [hit.key for hit in self.index.search_meaning(query, groups=months, top_k=top_k)]
        return past, [m["id"] for m in box if m["at"].startswith(this_month) and any(w in m["text"] for w in query.split())]


@pytest.fixture
def model():
    return StandIn()


@pytest.fixture
def memos(tmp_path, model):
    made = MemoSearch(tmp_path / "memos.sqlite3", model)
    yield made
    made.index.close()


def test_past_months_by_meaning_and_the_current_month_by_letters(memos):
    memos.refresh(BOX, "2026-12")
    assert memos.search(BOX, "ドライブ", "2026-12") == (["m1"], [])  # no word in common with the memo
    assert memos.search(BOX, "ランチ お金", "2026-12", top_k=2) == (["m2", "m3"], [])
    assert memos.search(BOX, "車 猫", "2026-12") == (["m1"], ["m4"])  # any one word is enough in the current month
    (hit,) = memos.index.search_meaning("お金", groups=["2026-10", "2026-11"], top_k=1)
    assert (hit.group, hit.key, hit.text) == ("2026-11", "m3", "来期の費用を見積もる") and 0.9 < hit.score <= 1.0001
    assert {h.group for h in memos.index.search_meaning("お金", groups=["2026-10"])} == {"2026-10"}
    assert [h.key for h in memos.index.search_meaning("車", groups=["2026-10"], keep=lambda _g, key: key != "m1")] == ["m2"]


def test_only_what_was_added_or_changed_goes_through_the_model(memos, model):
    memos.refresh(BOX, "2026-12")
    assert sorted(model.taken()) == sorted(m["text"] for m in BOX[:3])
    memos.refresh(BOX, "2026-12")
    assert model.taken() == []
    memos.refresh(BOX, "2027-01")  # December has become a past month
    assert model.taken() == ["車のタイヤ交換"]

    changed = [{**BOX[0], "text": "ランチの予約"}, *BOX[2:], memo("m5", "2026-11-30T09:00:00+09:00", "ドライブの計画")]
    memos.refresh(changed, "2027-01")  # m2 was deleted, m1 rewritten, m5 added
    assert sorted(model.taken()) == ["ドライブの計画", "ランチの予約"]
    assert memos.search(changed, "定食", "2027-01", top_k=1)[0] == ["m1"]


def test_interrupted_work_goes_on_where_it_stopped(memos, model):
    memos.index.update("2026-10", [Item.of(m["id"], m["text"]) for m in BOX[:2]])
    assert memos.index.embed_next(["2026-10"], limit=1) == 1
    assert memos.index.without_vectors(["2026-10", "2026-11"]) == {"2026-10": 1}
    memos.index.close()
    assert memos.index.embed_next(["2026-10"]) == 1 and memos.index.embed_next(["2026-10"]) == 0
    assert memos.index.without_vectors(["2026-10"]) == {} and len(model.taken()) == 2


def test_vectors_of_another_model_are_refused_until_they_are_gone(tmp_path, model):
    path, items = tmp_path / "i.sqlite3", [Item.of("a", "自動車"), Item.of("b", "定食")]
    first = TextIndex(path, embedder=model)
    first.update("x", items)
    first.embed_next(["x"])
    first.close()

    other = StandIn()
    other.name = "another"
    second = TextIndex(path, embedder=other)
    with pytest.raises(ToolRefused, match="stand-in"):
        second.search_meaning("車", groups=["x"])
    second.update("x", [*items, Item.of("c", "費用")])
    with pytest.raises(ToolRefused, match="stand-in"):
        second.embed_next(["x"])
    assert [h.key for h in second.search("定食", groups=["x"])] == ["b"]  # the search by words needs no model
    second.update("x", items, full=True)
    assert second.embed_next(["x"]) == 2 and second.search_meaning("車", groups=["x"], top_k=1)[0].key == "a"
    second.close()


def test_vectors_can_be_added_to_an_index_made_without_them(tmp_path, model):
    path, items = tmp_path / "i.sqlite3", [Item.of("a", "自動車")]
    plain = TextIndex(path)
    plain.update("x", items)
    with pytest.raises(ValueError):
        plain.search_meaning("車", groups=["x"])
    plain.close()
    with sqlite3.connect(path) as conn:
        assert "vectors" not in {name for (name,) in conn.execute("SELECT name FROM sqlite_master")}
    conn.close()
    index = TextIndex(path, embedder=model)
    assert index.search_meaning("車", groups=["x"]) == [] and model.taken() == []  # the model is not loaded for nothing
    assert index.embed_next(["x"]) == 1 and index.search_meaning("車", groups=["x"])[0].key == "a"
    index.close()


# --- The model on this computer, with a stand-in for the library ---


def fake_library(monkeypatch, text_embedding) -> None:
    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=text_embedding))


def test_the_model_is_opened_once_and_never_fetched_unless_allowed(monkeypatch, tmp_path):
    opened = []

    class TextEmbedding:
        def __init__(self, name, **kw) -> None:
            opened.append((name, kw))

        def embed(self, texts):
            return iter([[1.0, 0.0]] * len(texts))

    fake_library(monkeypatch, TextEmbedding)
    local = LocalEmbedder()
    assert local.embed(("a", "b")) == [[1.0, 0.0]] * 2 and len(local.embed(["c"])) == 1
    LocalEmbedder(tmp_path, download=True).embed(["a"])
    assert opened == [
        (LocalEmbedder.name, {"cache_dir": None, "local_files_only": True}),
        (LocalEmbedder.name, {"cache_dir": str(tmp_path), "local_files_only": False}),
    ]


def test_a_model_left_in_the_temporary_folder_is_copied_and_kept(monkeypatch, tmp_path):
    shared, mine = tmp_path / "shared", tmp_path / "app" / "models"
    folder = shared / "models--qdrant--paraphrase-multilingual-MiniLM-L12-v2-onnx-Q"
    snapshot = folder / "snapshots" / "abc"
    snapshot.mkdir(parents=True)
    (snapshot / "model_optimized.onnx").write_bytes(b"weights")
    (folder / "files_metadata.json").write_text("{}")
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(shared))
    seen = []

    class TextEmbedding:
        def __init__(self, _name, *, cache_dir, local_files_only) -> None:
            assert local_files_only
            seen.append(sorted(p.relative_to(cache_dir).as_posix() for p in Path(cache_dir).rglob("*") if p.is_file()))

        def embed(self, texts):
            return iter([[1.0]] * len(texts))

    fake_library(monkeypatch, TextEmbedding)
    unfinished = mine / folder.name / "blobs"
    unfinished.mkdir(parents=True)
    (unfinished / "x.incomplete").write_bytes(b"w")
    LocalEmbedder(mine).embed(["a"])
    assert seen == [[f"{folder.name}/files_metadata.json", f"{folder.name}/snapshots/abc/model_optimized.onnx"]]

    shutil.rmtree(shared)  # the temporary folder was cleaned
    LocalEmbedder(mine).embed(["a"])
    assert seen[1] == seen[0]


def test_the_copy_needs_no_longer_paths_than_the_model_itself(monkeypatch, tmp_path):
    """The names in the model are long; in a data folder that is deep, a longer working name passes the limit of Windows."""
    folder = tmp_path / "shared" / "models--qdrant--paraphrase-multilingual-MiniLM-L12-v2-onnx-Q"
    (folder / "snapshots" / "abc").mkdir(parents=True)
    (folder / "snapshots" / "abc" / "model_optimized.onnx").write_bytes(b"weights")
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(folder.parent))
    copied, copytree = [], shutil.copytree
    monkeypatch.setattr(shutil, "copytree", lambda source, target, *a, **kw: copied.append(Path(target)) or copytree(source, target, *a, **kw))
    fake_library(monkeypatch, lambda *_a, **_kw: types.SimpleNamespace(embed=lambda texts: [[1.0]] * len(texts)))
    LocalEmbedder(tmp_path / "models").embed(["a"])
    assert copied and len(str(copied[0])) <= len(str(tmp_path / "models" / folder.name))


def test_a_missing_library_or_model_is_said_in_words(monkeypatch):
    def broken(*_a, **_kw):
        raise ValueError("no such file")

    fake_library(monkeypatch, broken)
    with pytest.raises(ToolRefused, match="モデル"):
        LocalEmbedder().embed(["a"])
    monkeypatch.setitem(sys.modules, "fastembed", None)
    with pytest.raises(ToolRefused, match="fastembed"):
        LocalEmbedder().embed(["a"])
