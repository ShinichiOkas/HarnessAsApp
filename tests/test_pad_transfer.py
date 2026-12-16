"""comp-pad と、月とカテゴリごとの Markdown の行き来: 取り込み → 書き出し → 前のアプリの読み方で読み直す。"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from comp_pad_app import board as B
from comp_pad_app import notes_md as M
from comp_pad_app import transfer as T
from comp_pad_app.attachments import OCR_HEADING, Attachments
from comp_sdk import ToolRefused
from test_pad_e2e import running_pad

JST = timezone(timedelta(hours=9))


# ------------------------------------------------------------ 前のアプリの読み方（同じ正規表現と順番）
_BLOCK = re.compile(r"^## (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \(JST\)\s*\n+(.*)$", re.DOTALL)
_HEAD = re.compile(r"^(スクリーンショット|添付)[:：] (.+?)(?: — (.*))?$")
_ORIGINAL = re.compile(r"\[(?:原本|元ファイル)\]\(([^)]+)\)")
_CONVERTED = re.compile(r"\[テキスト変換\]\(([^)]+)\)")


def old_body(content: str) -> tuple[str, list[dict]]:
    text, found, held = [], [], None
    for line in content.splitlines():
        s = line.strip()
        if head := _HEAD.match(s):
            text += [held[0]] if held else []
            held = (line, head[1], (head[3] or "").strip())
        elif link := _ORIGINAL.search(s):
            found.append({"label": held and held[1], "summary": held[2] if held else "", "original": link[1], "converted": ""})
            held = None
        elif (link := _CONVERTED.search(s)) and found:
            found[-1]["converted"] = link[1]
        elif found and s.startswith("-") and "内容未解析" in s:
            pass
        elif not s:
            text += [] if held else [""]
        else:
            text += [held[0]] if held else []
            held = None
            text.append(line)
    text += [held[0]] if held else []
    return re.sub(r"\n{3,}", "\n\n", "\n".join(text)).strip(), found


def old_read(data: Path) -> list[dict]:
    """前のアプリが `data` から読むメモ。添付の場所は、実在する原本と変換した文字の中身に替える。"""
    memos = []
    for md in sorted((data / "notes").glob("*/*.md")):
        for block in md.read_text(encoding="utf-8").split("\n\n---\n"):
            at = block.strip().find("## ")
            if at < 0 or not (m := _BLOCK.match(block.strip()[at:])):
                continue
            try:
                when = datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            text, links = old_body(m[2].strip())
            memos.append((when, md.stem, text, tuple(
                (a["label"], Path(a["original"]).name, a["summary"], _bytes(md.parent / a["original"]), _bytes(md.parent / a["converted"]) if a["converted"] else None)
                for a in links)))
    return sorted(memos, key=repr)


def _bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


# ------------------------------------------------------------ 見本
def entry(at: str, body: str) -> str:
    return f"## {at} (JST)\n\n{body}\n\n---\n"


def old_attachment(label: str, day: str, name: str, summary: str, converted: bool = True) -> str:
    where = f"../../attachments/{day}/{name}"
    return f"{label}: {name}{summary and ' — ' + summary}\n\n- [原本]({where})\n" + (
        f"- [テキスト変換]({where}.md)" if converted else "- 内容未解析 (markitdown 変換失敗)")


def old_folder(root: Path, notes: dict[str, str], files: dict[str, bytes] | None = None) -> Path:
    for name, text in notes.items():
        md = root / "notes" / name
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_bytes(f"# {md.stem}\n\n{text}".replace("\n", "\r\n").encode("utf-8"))  # 前のアプリは Windows で CRLF
    for name, data in (files or {}).items():
        target = root / "attachments" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return root


def sample(root: Path) -> Path:
    return old_folder(root, {
        "2026-08/会議.md": entry("2026-08-31 23:59:59", "# 貼った見出し\n\n## 小見出し\n\n- 見積は来週")
        + entry("2026-08-31 09:00:00", "図を見て\n\n" + old_attachment("スクリーンショット", "2026-08-31", "shot.png", "売上 120 万")
                + "\n\n" + old_attachment("添付", "2026-08-31", "報告 書.pdf", "", converted=False)),
        "2026-09/inbox.md": entry("2026-09-01 00:00:00", "月の初め") + entry("2026-09-01 00:00:00", "月の初め"),  # 2 回記録された物
        "2026-09/買い物.md": entry("2026-09-02 08:00:00", "添付: これは手で書いた行\n\n牛乳"),
    }, {
        "2026-08-31/shot.png": b"PNG", "2026-08-31/shot.png.md": f"{OCR_HEADING}\n\n売上 120 万\n\n利益 30 万\n".encode(),
        "2026-08-31/報告 書.pdf": b"PDF", "2026-08-31/使っていない.txt": b"x",
    })


def everything(root: Path) -> dict[str, tuple[bytes, int]]:
    return {p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}


class Box:
    """盤とデータ領域だけの箱。取り込みの計画を、そのまま当てる。"""

    def __init__(self, data: Path) -> None:
        self.files, self.doc = Attachments(lambda: data), B.empty()

    def take(self, root: Path) -> dict:
        plan = T.Plan(T.Source.find(str(root)), self.files)
        new = plan.new_notes(self.doc)
        plan.copy()
        self.doc, _, failures = B.apply(self.doc, [{"action": "add_entry", **n} for n in new])
        assert not failures
        return plan.report(len(new))


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path / "data")


# ------------------------------------------------------------ 往復
def test_what_was_taken_in_and_written_out_reads_the_same_in_the_old_app(box, tmp_path):
    old = sample(tmp_path / "old")
    before = everything(old)
    report = box.take(old)
    assert report["notes"] == {"found": 5, "added": 5, "already": 0, "first": "2026-08-31", "last": "2026-09-02", "joined": 0}
    assert report["attachments"]["copied"] == 3 and not report["unreadable_count"] and not report["attachments"]["missing_count"]

    out = Path(T.write_out(box.doc, box.files, tmp_path / "out", "メモ箱")["folder"])
    assert old_read(out) == old_read(old) and len(old_read(out)) == 5
    raw = (out / "notes" / "2026-08" / "会議.md").read_bytes()
    assert raw.startswith("# 会議".encode()) and (b"\r\n" in raw) == (os.linesep == "\r\n")

    again = box.take(old)
    assert (again["notes"]["added"], again["attachments"]["copied"], again["attachments"]["already"]) == (0, 0, 3)
    assert box.take(out)["notes"]["added"] == 0  # 書き出した物を戻しても増えない
    assert everything(old) == before  # 元のファイルは中身も時刻も変わらない


def test_sorting_or_editing_in_the_box_does_not_bring_the_old_one_back(box, tmp_path):
    old = sample(tmp_path / "old")
    box.take(old)
    target = next(e for e in box.doc["entries"] if e["text"] == "月の初め")
    box.doc, _, failures = B.apply(box.doc, [{"action": "update_entry", "id": target["id"], "category": "予定", "text": "直した"}])
    assert not failures and box.take(old)["notes"]["added"] == 0

    moved = old / "notes" / "2026-09" / "予定.md"  # 前のアプリの側で仕分けられた
    (old / "notes" / "2026-09" / "買い物.md").rename(moved)
    assert box.take(old)["notes"]["added"] == 0


def test_only_the_notes_written_since_are_added(box, tmp_path):
    old = sample(tmp_path / "old")
    box.take(old)
    with (old / "notes" / "2026-09" / "inbox.md").open("a", encoding="utf-8") as f:
        f.write(entry("2026-09-05 10:00:00", "後から書いた"))
    assert box.take(old)["notes"]["added"] == 1 and box.doc["entries"][-1]["text"] == "後から書いた"


# ------------------------------------------------------------ 読み方
def test_broken_blocks_are_reported_and_the_rest_is_read():
    memos, broken = M.read("# inbox\n\n" + entry("2026-13-01 00:00:00", "月が無い") + entry("2026-09-01 10:00:00", "読める")
                           + entry("2026-09-01 11:00:00", "") + "\n\n")
    assert [m.text for m in memos] == ["読める"]
    assert [(b.line, b.head[:22]) for b in broken] == [(3, "## 2026-13-01 00:00:00"), (13, "2026-09-01 11:00:00（本文")]


def test_a_rule_inside_a_note_does_not_cut_it():
    text = "前\n\n---\n後\n\n---\n\n終わり\n\n---"
    written = M.write("inbox", [M.Memo(datetime(2026, 9, 1, tzinfo=JST), text), M.Memo(datetime(2026, 9, 2, tzinfo=JST), "次")])
    assert written.count("\n\n---\n") == 2  # 前のアプリも、メモの境目だけで切る
    assert [m.text for m in M.read(written)[0]] == [text, "次"]

    (first, second), broken = M.read("# inbox\n\n" + entry("2026-09-01 10:00:00", "前\n\n---\n後") + entry("2026-09-02 10:00:00", "次"))
    assert (first.text, first.joined, second.text, broken) == ("前\n\n---\n後", True, "次", [])  # 前のアプリが切っていた続きも失わない


def test_the_oldest_style_and_half_written_attachments_are_read():
    text, links = M.read_body(
        "見て\n\nスクリーンショット: a (1).png — ```\n\n[元ファイル](C:\\old\\a (1).png)\n[テキスト変換](C:\\old\\a (1).png.md)\n\n"
        "添付: 手で書いた行\n\n- [原本](../../attachments/2026-05-01/b.txt)\n\n参考は [原本](https://example.com/x) です")
    assert links[0] == M.Link("スクリーンショット", "C:\\old\\a (1).png", "", "C:\\old\\a (1).png.md")  # 囲みの記号だけの要約は捨てる
    assert (links[1].label, links[1].name) == ("添付", "b.txt") and len(links) == 2
    assert text == "見て\n\n参考は [原本](https://example.com/x) です"


# ------------------------------------------------------------ 添付
def test_attachments_are_found_from_old_absolute_links_and_never_from_outside(box, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("外", encoding="utf-8")
    old = old_folder(tmp_path / "old", {"2026-05/inbox.md":
        entry("2026-05-01 10:00:00", "添付: a.txt\n\n[元ファイル](D:/moved/pad/attachments/2026-05-01/a.txt)")
        + entry("2026-05-01 11:00:00", "添付: secret.txt\n\n- [原本](../../../secret.txt)")
        + entry("2026-05-01 12:00:00", "添付: lost.png — 1 行目だけ\n\n- [原本](../../attachments/2026-05-01/lost.png)")},
        {"2026-05-01/a.txt": b"a"})
    report = box.take(old)
    paths = [e["attachments"][0]["path"] for e in box.doc["entries"]]
    assert paths[0] == "attachments/2026-05-01/a.txt" and box.files.resolve(paths[0]).read_bytes() == b"a"
    assert paths[1] == str(outside) and report["attachments"]["missing_count"] == 2
    assert not box.files.view(box.doc["entries"][1]["attachments"][0])["exists"]
    assert "1 行目だけ" in box.files.text(paths[2])  # 残っていた 1 行で探せる
    assert box.take(old)["notes"]["added"] == 0


def test_a_different_file_of_the_same_name_gets_a_number_and_ours_stays(box, tmp_path):
    ours = box.files.place("attachments/2026-08-31/shot.png")
    ours.parent.mkdir(parents=True)
    ours.write_bytes(b"OURS")
    report = box.take(sample(tmp_path / "old"))
    assert report["attachments"]["renamed"] == ["attachments/2026-08-31/shot_1.png"] and ours.read_bytes() == b"OURS"
    path = next(a["path"] for e in box.doc["entries"] for a in e["attachments"] if a["label"] == "スクリーンショット")
    assert box.files.resolve(path).read_bytes() == b"PNG" and "利益" in box.files.text(path)
    assert box.take(tmp_path / "old")["attachments"] == {**report["attachments"], "copied": 0, "already": 3, "renamed": report["attachments"]["renamed"]}


def test_text_split_into_letters_is_joined_but_what_an_ai_read_is_left(box, tmp_path):
    split = f"{OCR_HEADING}\n\n売 上 の 報 告\n".encode()
    old = old_folder(tmp_path / "old", {"2026-05/inbox.md": entry("2026-05-01 10:00:00", old_attachment("スクリーンショット", "2026-05-01", "a.png", "売 上 の 報 告"))},
                     {"2026-05-01/a.png": b"A", "2026-05-01/a.png.md": split, "2026-05-01/b.png": b"B", "2026-05-01/b.png.md": f"{OCR_HEADING}\n\n# 見出し\n\n- A 社 と\n".encode()})
    assert box.take(old)["attachments"]["fixed_texts"] == 1
    assert "売上の報告" in box.files.text("attachments/2026-05-01/a.png") and "A 社 と" in box.files.text("attachments/2026-05-01/b.png")
    box.files.place("attachments/2026-05-01/a.png.md").write_text("こちらで読み直した", encoding="utf-8")
    box.take(old)
    assert box.files.text("attachments/2026-05-01/a.png") == "こちらで読み直した"


# ------------------------------------------------------------ 断り
def test_a_folder_without_notes_is_refused(tmp_path):
    for folder, why in ((str(tmp_path), "月ごとのメモ"), (str(tmp_path / "none"), "フォルダーがありません"), ("notes", "完全な場所")):
        with pytest.raises(ToolRefused, match=why):
            T.Source.find(folder)
    old = sample(tmp_path / "old")
    assert T.Source.find(str(old / "notes")).root == T.Source.find(f'"{old}"').root == old


def test_exporting_twice_never_writes_over_the_first(box, tmp_path):
    box.take(sample(tmp_path / "old"))
    one, two = (T.write_out(box.doc, box.files, tmp_path / "out", "箱") for _ in range(2))
    assert one["folder"] != two["folder"] and everything(Path(one["folder"])).keys() == everything(Path(two["folder"])).keys()


# ------------------------------------------------------------ 本物の口
@pytest.mark.asyncio
async def test_both_the_gui_and_the_ai_take_in_and_write_out(tmp_path):
    old = sample(tmp_path / "old")
    before = everything(old)
    async with running_pad(tmp_path / "home") as (ai, gui):
        tried = await gui("entries", action="import", path=str(old))
        assert tried["ok"] and tried["dry_run"] and tried["notes"]["added"] == 5
        assert not (await ai("entries")).get("total")  # 試し実行は何も書かない
        assert not list((tmp_path / "home").rglob("shot.png"))

        done = await gui("entries", action="import", path=str(old), dry_run=False)
        assert done["notes"]["added"] == 5 and not done["failed"]
        again = await ai("entries", action="import", path=str(old), dry_run=False)
        assert again["notes"]["added"] == 0 and (await ai("entries"))["total"] == 5

        day = await ai("entries", start="2026-08-31", end="2026-08-31", oldest_first=True)
        assert [e["at"][:19] for e in day["entries"]] == ["2026-08-31T09:00:00", "2026-08-31T23:59:59"]
        assert (await gui("entries", topic="利益"))["total"] == 1  # 画像の文字でも当たる
        assert (await ai("entries", start="2026-09-02", end="2026-09-01"))["code"] == "bad_period"

        for who, into in ((gui, str(tmp_path / "out")), (ai, "")):
            out = Path((await who("entries", action="export", path=into))["folder"])
            assert old_read(out) == old_read(old)
        assert (await ai("entries", action="import", path=str(tmp_path / "none")))["ok"] is False
    assert everything(old) == before


# ------------------------------------------------------------ 前のアプリのテストから移した物（入力は元のまま）
OLD_BODIES = {
    "本文と添付": ("内容を教えて\n\nスクリーンショット: shot.png — 全体図\n\n- [原本](../../attachments/2026-09-01/shot.png)\n- [テキスト変換](../../attachments/2026-09-01/shot.png.md)",
              "内容を教えて", [("スクリーンショット", "shot.png", "全体図", "../../attachments/2026-09-01/shot.png.md")]),
    "古い書き方": ("スクリーンショット: スクリーンショット 2026-05-27 113542.png\n\n[元ファイル](C:/x/pad/attachments/2026-05-27/スクリーンショット 2026-05-27 113542.png)",
              "", [("スクリーンショット", "スクリーンショット 2026-05-27 113542.png", "", "")]),
    "内容未解析": ("添付: doc.xyz\n\n- [原本](../../attachments/2026-09-01/doc.xyz)\n- 内容未解析 (markitdown 変換失敗)", "", [("添付", "doc.xyz", "", "")]),
    "リンクの無い見出し風の行": ("添付: あとで送る資料.pdf\nよろしく", "添付: あとで送る資料.pdf\nよろしく", []),
    "いくつもの添付": ("まとめて送る\n\n添付: a.pdf — 要約A\n\n- [原本](/x/a.pdf)\n- [テキスト変換](/x/a.pdf.md)\n\n添付: b.png\n\n- [原本](/x/b.png)\n- 内容未解析 (markitdown 変換失敗)",
                "まとめて送る", [("添付", "a.pdf", "要約A", "/x/a.pdf.md"), ("添付", "b.png", "", "")]),
}


@pytest.mark.parametrize("body, text, links", OLD_BODIES.values(), ids=OLD_BODIES)
def test_bodies_of_the_old_tests_are_split_the_same(body, text, links):
    got, found = M.read_body(body)
    assert (got, [(a.label, a.name, a.summary, a.converted) for a in found]) == (text, links)
    old_text, old_links = old_body(body)
    assert (got, [a.original for a in found]) == (old_text, [a["original"] for a in old_links])


def test_a_link_inside_a_sentence_stays_in_the_note():
    body = "詳しくは [原本](../../attachments/2026-05-01/a.png) を見て\n続き [元ファイル](b.txt)"
    assert M.read_body(body) == (body, ())  # 前のアプリはここを添付と見て、文を見せない


def test_files_of_the_old_tests_are_read_the_same():
    text = ("# x\n\n## 2026-05-26 15:45:00 (JST)\n\nok\n\n---\n## 2026-13-45 99:99:99 (JST)\n\nbad date\n\n---\n## not a timestamp\n\nbad\n\n---\n")
    memos, broken = M.read(text)
    assert [m.text for m in memos] == ["ok"] and [b.line for b in broken] == [8, 13]
    (one, two), _ = M.read("# 仕事\n\n" + entry("2026-05-26 15:45:00", "前置き\n\n## 小見出し\n\n中身") + entry("2026-05-26 15:50:00", "上\n---\n下"))
    assert (one.text, two.text) == ("前置き\n\n## 小見出し\n\n中身", "上\n---\n下")


def test_only_month_folders_are_read(tmp_path):
    old = old_folder(tmp_path, {"2026-05/仕事.md": entry("2026-05-26 15:45:00", "読む"), "misc/ignored.md": "", "2026-5/ignored2.md": ""})
    (old / "notes" / "stray.md").write_text("x", encoding="utf-8")
    assert [p.name for p in T.Source.find(str(old)).note_files()] == ["仕事.md"]


def test_a_summary_that_is_only_a_code_fence_is_taken_from_the_text(box, tmp_path):
    def shot(minute: int, name: str) -> str:
        where = f"../../attachments/2026-09-11/{name}"
        return entry(f"2026-09-11 12:{minute}:20", f"スクリーンショット: {name} — ```\n\n- [原本]({where})")
    old = old_folder(tmp_path / "old", {"2026-09/スクショ.md": shot(19, "late.png") + shot(20, "empty.png") + shot(21, "gone.png")}, {
        "2026-09-11/late.png": b"x", "2026-09-11/late.png.md": f"{OCR_HEADING}\n\n~~~\nls -la\n~~~\n".encode(),
        "2026-09-11/empty.png": b"x", "2026-09-11/empty.png.md": f"{OCR_HEADING}\n\n```\n```\n".encode(), "2026-09-11/gone.png": b"x"})
    box.take(old)
    assert [box.files.view(e["attachments"][0])["summary"] for e in box.doc["entries"]] == ["ls -la", "", ""]


def test_split_text_of_the_old_tests_is_joined_the_same(box, tmp_path):
    split, vision = "議 論 の 進 め 方\nAI 工 ー ジ ェ ン ト : デ ー タ 学 習", "## 自己紹介\n\n- 重松 路威**\n1. 添付 ドキュメント"
    old = old_folder(tmp_path / "old", {"2026-07/inbox.md": entry("2026-07-02 10:00:00", "一")}, {
        "2026-07-02/split.png": b"x", "2026-07-02/split.png.md": f"{OCR_HEADING}\r\n\r\n{split}\r\n".encode(),
        "2026-07-02/vision.png": b"y", "2026-07-02/vision.png.md": f"{OCR_HEADING}\n\n{vision}\n".encode()})
    box.take(old)
    joined, left = (box.files.place(f"attachments/2026-07-02/{n}.png.md").read_text(encoding="utf-8") for n in ("split", "vision"))
    assert joined.startswith(OCR_HEADING + "\n") and "議論の進め方" in joined and "AI工ージェント:データ学習" in joined
    assert left == f"{OCR_HEADING}\n\n{vision}\n"
