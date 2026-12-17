"""comp-pad の意味検索: 過去の月は意味、当月は文字の一致。モデルは代役。本物で通す手順は comp-pad/docs/features.md の §13。"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from comp_pad_app import recall as R
from comp_pad_app import search as S
from comp_pad_app.attachments import Attachments
from comp_sdk import ToolRefused
from test_pad_attachments import FakeApp
from test_pad_e2e import running_pad
from test_sdk_meaning_search import StandIn

NOW = datetime(2026, 12, 17, 9)


def note(i: str, at: str, text: str, category: str = "inbox", *attachments: str) -> dict:
    return {"id": i, "at": at + "+09:00", "category": category, "text": text,
            "attachments": [{"label": "スクリーンショット", "filename": Path(a).name, "path": a} for a in attachments]}


BOX = {"entries": [
    note("m1", "2026-10-03T09:00:00", "自動車の点検を予約した"),
    note("m2", "2026-10-09T12:00:00", "駅前で食べた", "inbox", "attachments/2026-10-09/menu.png"),
    note("m3", "2026-11-20T18:00:00", "来期の費用を見積もる", "会議"),
    note("m4", "2026-12-01T08:00:00", "車のタイヤ交換"),
    note("m5", "2026-12-02T08:00:00", "集合は 9 時", "ドライブ"),
]}


@pytest.fixture
def model(monkeypatch):
    made = StandIn()
    monkeypatch.setattr(R, "LocalEmbedder", lambda *_a, **_kw: made)
    return made


@pytest.fixture
async def recall(tmp_path):
    files = Attachments(lambda: tmp_path)
    beside = files.place("attachments/2026-10-09/menu.png.md")
    beside.parent.mkdir(parents=True)
    beside.write_text("日替わり定食 900 円", encoding="utf-8")
    made = R.Recall(FakeApp(tmp_path), files, now=lambda: NOW)
    yield made
    await made._stop()


def ids(entries: list[dict]) -> list[str]:
    return [e["id"] for e in entries]


@pytest.mark.asyncio
async def test_past_months_by_meaning_and_this_month_by_any_word(recall, model):
    r = await recall.search("box", BOX, "ドライブ", top=1)
    assert ids(r["past"]) == ["m1"] and r["past"][0]["month"] == "2026-10"  # 同じ言葉は 1 つも無い
    assert ids(r["recent"]) == ["m5"]  # 当月はカテゴリ名も見る
    assert (r["searched_months"], r["not_ready_months"], r["meaning_error"]) == (["2026-10", "2026-11"], [], "")

    r = await recall.search("box", BOX, "ランチ", top=1)
    assert ids(r["past"]) == ["m2"]  # 画像の文字でも意味で当たる
    assert r["past"][0]["matches"] == [{"where": "ocr", "path": "attachments/2026-10-09/menu.png", "filename": "menu.png", "snippet": "日替わり定食 900 円"}]
    assert ids((await recall.search("box", BOX, "タイヤ、費用"))["recent"]) == ["m4"]  # どれか 1 語
    assert ids((await recall.search("box", BOX, "費用"))["past_by_words"]) == ["m3"]


@pytest.mark.asyncio
async def test_the_period_narrows_the_answer_but_not_the_index(recall, model):
    await recall.search("box", BOX, "お金")
    model.taken()
    r = await recall.search("box", BOX, "お金", start="2026-10-05", end="2026-10")
    assert ids(r["past"]) == ["m2"] and not r["recent"]
    await recall.search("box", BOX, "お金")
    assert model.taken() == ["お金", "お金"]  # メモは計算し直さない


@pytest.mark.asyncio
async def test_sorting_costs_nothing_and_a_changed_or_deleted_note_is_followed(recall, model):
    await recall.search("box", BOX, "車")
    model.taken()
    first, *rest = BOX["entries"]
    await recall.search("box", {"entries": [{**first, "category": "用事"}, *rest]}, "車")
    assert model.taken() == ["車"]
    r = await recall.search("box", {"entries": [{**first, "text": "お金を下ろす"}, *rest]}, "お金", top=2)
    assert set(ids(r["past"])) == {"m1", "m3"}
    assert "m1" not in ids((await recall.search("box", {"entries": rest}, "お金"))["past"])


@pytest.mark.asyncio
async def test_without_the_model_the_rest_still_answers(recall, monkeypatch):
    class Missing:
        name = "missing"

        def embed(self, _texts):
            raise ToolRefused("モデルがありません。")

    monkeypatch.setattr(R, "LocalEmbedder", lambda *_a, **_kw: Missing())
    r = await recall.search("box", BOX, "費用 タイヤ")
    assert (r["ok"], r["meaning_error"], r["past"]) == (True, "モデルがありません。", [])
    assert ids(r["past_by_words"]) == ["m3"] and ids(r["recent"]) == ["m4"]


@pytest.mark.asyncio
async def test_what_is_not_ready_yet_is_said_and_goes_on_behind(recall, model, monkeypatch):
    import threading
    gate, embed = threading.Event(), model.embed
    monkeypatch.setattr(model, "embed", lambda texts: (gate.wait(10) if len(texts) > 1 else None, embed(texts))[1])
    monkeypatch.setattr(R, "WAIT", 0.05)
    r = await recall.search("box", BOX, "車")
    assert [m["month"] for m in r["not_ready_months"]] == ["2026-10", "2026-11"] and ids(r["recent"]) == ["m4"]
    gate.set()
    await recall._working["box"]
    assert ids((await recall.search("box", BOX, "ドライブ", top=1))["past"]) == ["m1"]


@pytest.mark.asyncio
async def test_a_broken_index_is_made_again(recall, model, tmp_path):
    (tmp_path / "index").mkdir()
    (tmp_path / "index" / "box.sqlite3").write_bytes(b"not a database" * 100)
    r = await recall.search("box", BOX, "ドライブ", top=1)
    assert ids(r["past"]) == ["m1"] and not r["meaning_error"]
    assert sqlite3.connect(tmp_path / "index" / "box.sqlite3").execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_terms_of_this_month():
    assert R.terms_of("会議、A社　の 見積.") == ["会議", "A社", "見積"]
    assert R.terms_of("A2A 連携の議論") == ["A2A", "連携の議論"] and R.terms_of("a 連携 b") == ["連携"] and R.terms_of("犬") == ["犬"]
    assert R.terms_of("犬 猫") == ["犬 猫"] and R.terms_of("　") == []


def test_a_period_takes_both_ends_and_bad_ones_are_refused(tmp_path):
    files = Attachments(lambda: tmp_path)
    def find(**kw):
        return S.search(BOX, files, oldest_first=True, **kw)
    assert ids(find(start="2026-10-09", end="2026-11-20")["entries"]) == ["m2", "m3"]
    assert ids(find(start="2026-12")["entries"]) == ["m4", "m5"] and ids(find(end="2026-10-03T09:00")["entries"]) == ["m1"]
    assert ids(find(topic="ドライブ")["entries"]) == ["m5"] and ids(find(start="2026-10", end="2026-11", topic="費用")["entries"]) == ["m3"]
    for bad in ({"start": "昨日"}, {"end": "2026-13-01"}, {"start": "2026-12-02", "end": "2026-12-01"}):
        assert find(**bad)["code"] == "bad_period"


# ------------------------------------------------------------ 本物の口（モデルだけ代役）
FAKE_LIBRARY = '''
ROWS = [("車", "自動車", "ドライブ"), ("予算", "費用", "お金")]


class TextEmbedding:
    def __init__(self, _name, *, cache_dir, local_files_only, **_kw):
        import pathlib
        if not list(pathlib.Path(cache_dir).rglob("*.onnx")):
            if local_files_only:
                raise ValueError("no model here")
            pathlib.Path(cache_dir).mkdir(parents=True, exist_ok=True)
            (pathlib.Path(cache_dir) / "fetched.onnx").write_bytes(b"w")

    def embed(self, texts):
        return iter([[7.0 * any(w in t for w in row) for row in ROWS] + [1.0] for t in texts])
'''


@pytest.mark.asyncio
async def test_the_gui_and_the_ai_recall_a_past_note_with_other_words(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "fastembed.py").write_text(FAKE_LIBRARY, encoding="utf-8")
    async with running_pad(tmp_path / "home", PYTHONPATH=str(tmp_path / "lib")) as (ai, gui):
        await gui("add", text="ドライブの行き先を決める")
        rev = (await ai("listen", timeout=5))["revision"]
        assert (await ai("write", base_revision=rev, ops=[
            {"action": "add_entry", "at": "2020-05-01T09:00:00+09:00", "text": "自動車の点検を予約した"},
            {"action": "add_entry", "at": "2020-06-01T09:00:00+09:00", "text": "来期の費用を見積もる"}]))["ok"]

        r = await ai("entries", action="recall", q="ドライブ", limit=1)
        assert r["meaning_error"] and not r["past"] and [e["text"] for e in r["recent"]] == ["ドライブの行き先を決める"]

        assert (await gui("fetch_model"))["ok"]  # 人が押した時だけ取りに行く
        for who in (gui, ai):
            for q in ("ドライブ", "ドライブ"):  # 2 度目も同じ
                r = await who("entries", action="recall", q=q, limit=1)
                assert [e["text"] for e in r["past"]] == ["自動車の点検を予約した"] and not r["meaning_error"]
        assert next((tmp_path / "home").rglob("index/*.sqlite3")).stat().st_size
        assert list((tmp_path / "home").rglob("models/fetched.onnx"))


def test_a_long_period_is_read_to_the_end_without_a_gap(tmp_path):
    box = {"entries": [note(f"n{i}", f"2026-07-{1 + i // 30:02d}T09:{i % 60:02d}:00", "会議" if i % 2 else "買い物") for i in range(450)]}
    files, got, offset = Attachments(lambda: tmp_path), [], 0
    while True:
        r = S.search(box, files, start="2026-07-01", end="2026-07-31", oldest_first=True, limit=200, offset=offset)
        got += ids(r["entries"])
        offset += len(r["entries"])
        if not r["has_more"]:
            break
    assert got == ids(box["entries"])
