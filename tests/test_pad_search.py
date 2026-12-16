"""comp-pad の「探す」: 画像から読み取った文字と、文書の中身でも見つかる。"""
from __future__ import annotations

from pathlib import Path

import pytest

from comp_pad_app import board as B
from comp_pad_app import search as S
from comp_pad_app.attachments import Attachments


@pytest.fixture
def box(tmp_path):
    """`put(本文, (添付の名前, 読み取った文字か None), …)` でメモを足し、`find(言葉)` で探す。"""

    class Box:
        files = Attachments(lambda: tmp_path)
        doc = B.empty()

        def keep(self, name: str, text: str | None, *, heading: bool = True) -> dict[str, str]:
            path = f"attachments/2026-09-01/{name}"
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x")
            if text is not None:
                target.with_name(name + ".md").write_text(f"## OCR 抽出テキスト\n\n{text}\n" if heading else text, encoding="utf-8")
            return {"label": "添付", "filename": name, "path": path}

        def put(self, text: str, *attachments: dict[str, str]) -> None:
            day = len(self.doc["entries"]) + 1
            self.doc, _, failures = B.apply(self.doc, [
                {"action": "add_entry", "at": f"2026-09-{day:02}T09:00:00+09:00", "text": text, "attachments": list(attachments)}])
            assert not failures

        def find(self, q: str, **kw) -> list[dict]:
            return S.search(self.doc, self.files, q=q, **kw)["entries"]

    return Box()


def test_the_whole_text_of_a_screenshot_is_found_with_an_excerpt(box):
    long = "設定画面\n\n" + "前置き。" * 30 + "\nプロキシの例外リストに\n社内ドメインを追加" + "。続き" * 30
    box.put("", box.keep("shot.png", long))
    [entry] = box.find("例外リスト")
    assert entry["attachments"][0]["summary"] == "設定画面"  # 要約は 1 行目だけ
    [match] = entry["matches"]
    assert (match["where"], match["filename"]) == ("ocr", "shot.png")
    assert match["snippet"].startswith("…") and match["snippet"].endswith("…")
    assert "例外リストに 社内ドメイン" in match["snippet"] and len(match["snippet"]) < 100


def test_a_document_is_found_by_what_is_inside(box):
    box.put("", box.keep("plan.pdf", "# 計画\n\n予算", heading=False))
    assert [m["where"] for m in box.find("予算")[0]["matches"]] == ["file_text"]


def test_text_that_arrives_or_changes_later_is_found(box):
    box.put("", late := box.keep("late.png", None))
    assert box.find("遅れて") == []
    box.keep("late.png", "遅れて届いた本文")
    assert box.find("遅れて")[0]["attachments"][0]["converted_file"].endswith("late.png.md")
    box.keep("late.png", "読み直した本文です")
    assert box.find("遅れて") == [] and len(box.find("読み直した")) == 1
    (Path(box.files.resolve(late["path"])).with_name("late.png.md")).unlink()
    assert box.find("読み直した") == []


def test_the_heading_the_app_adds_is_not_searched(box):
    box.put("", box.keep("shot.png", "本文だけ"))
    assert box.find("抽出テキスト") == []


def test_every_word_must_hit_somewhere_in_the_note(box):
    box.put("会議のメモ", box.keep("shot.png", "第3四半期の Budget"))
    assert len(box.find("会議 budget")) == 1 and len(box.find("会議　BUDGET shot")) == 1
    assert box.find("会議 休暇") == []


def test_an_image_without_text_is_found_by_its_name(box):
    box.put("", box.keep("whiteboard.png", None))
    [entry] = box.find("whiteboard", kind="image")
    assert entry["attachments"][0]["converted_file"] == "" and entry["matches"][0]["where"] == "name"


def test_the_longest_word_decides_where_the_excerpt_starts(box):
    box.put("予" + "あ" * 100 + "予算書")
    assert "予算書" in box.find("予算書")[0]["matches"][0]["snippet"]


def test_excerpts_of_one_note_stop_at_five(box):
    box.put("", *(box.keep(f"p{i}.png", "共通の語") for i in range(8)))
    assert len(box.find("共通の語")[0]["matches"]) == 5


def test_a_screenshot_recorded_twice_is_shown_twice(box):
    shot = box.keep("shot.png", "全体図")
    box.put("", shot)
    box.put("内容を教えて", shot)
    found = box.find("全体図", kind="image")
    assert [e["text"] for e in found] == ["内容を教えて", ""]
    assert found[0]["attachments"] == found[1]["attachments"]


def test_text_outside_the_data_folder_is_not_read(box, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.png").write_bytes(b"x")
    (outside / "secret.png.md").write_text("秘密の内容", encoding="utf-8")
    box.put("", {"label": "添付", "filename": "secret.png", "path": (outside / "secret.png").as_posix()})
    assert box.find("秘密") == []
    [att] = box.find("")[0]["attachments"]
    assert not att["exists"] and att["file"] == att["converted_file"] == ""
