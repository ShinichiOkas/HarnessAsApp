"""comp-pad の添付: 取り込みから送信・後始末まで。実プロセスの GUI の口と、部品の両方で確かめる。"""
from __future__ import annotations

import asyncio
import base64
import io
import json
from types import SimpleNamespace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

from comp_pad_app import board as B
from comp_pad_app import attachments as A
from comp_pad_app import intake, texts
from comp_pad_app import search as S
from comp_pad_app.attachments import BYTES_MAX, AttachmentError, Attachments, decode, safe_filename, summarize
from comp_pad_app.pending import Pending
from comp_pad_app.reading import READ
from comp_pad_app.reading.result import Reading
from test_pad_e2e import running_pad


def _png(mode: str = "RGB", size: tuple[int, int] = (320, 200)) -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, "red").save(out, "PNG")
    return out.getvalue()


def _file(name: str, data: bytes) -> dict[str, str]:
    return {"name": name, "data_base64": "data:application/octet-stream;base64," + base64.b64encode(data).decode()}


class FakeApp:
    """部品だけを試すための App の代わり。`state` は AI の様子（listening・working・空）、`told` は AI への知らせ。"""

    on_start = on_stop = staticmethod(lambda fn: fn)

    def __init__(self, data_dir: Path, **environ: str) -> None:
        self.data_dir, self.environ, self.ui_mode = data_dir, environ, "window"
        self.state, self.told = "", []
        self.whiteboard_instance = SimpleNamespace(
            presence=lambda: SimpleNamespace(listening=self.state == "listening", active=("agent",) if self.state else ()))

    async def notify_agent(self, message: str, **_kw) -> dict:
        self.told.append(message)
        return {"ok": True, "listening": self.state == "listening"}


async def _pending(gui, count: int) -> list[dict]:
    """`count` 件が載り、読み取りも終わるまで待つ。"""
    async with asyncio.timeout(30):
        while True:
            items = (await gui("attachments"))["items"]
            if len(items) == count and not any(i["converting"] for i in items):
                return items
            await asyncio.sleep(0.1)


@pytest.mark.asyncio
async def test_files_become_one_note_with_the_text_and_open_from_the_list(tmp_path):
    async with running_pad(tmp_path) as (ai, gui):
        done = await gui("attach", files=[_file("図.png", _png()), _file("図.png", _png()), _file("..", b"x"), {"name": "壊れ.txt", "data_base64": "???"}])
        assert done["count"] == 2 and [r["code"] for r in done["rejected"]] == ["bad_name", "bad_base64"]
        items = await _pending(gui, 2)
        assert [i["filename"] for i in items] == ["図.png", "図_1.png"] and all(i["is_image"] and i["exists"] for i in items)
        assert (await ai("attachments"))["items"] == items  # AI にも見える

        assert (await gui("detach", path=items[1]["path"]))["items"] == items[:1]
        assert (await gui("detach", path=items[1]["path"]))["code"] == "not_found"
        waiting = asyncio.create_task(ai("listen", timeout=20))
        sent = await gui("add", text="受付の図")
        assert sent["ok"] and (await gui("attachments"))["items"] == []
        assert items[0]["filename"] in (await asyncio.wait_for(waiting, 20))["board_view"]
        assert (await gui("add", text=" "))["code"] == "empty"

        for kind, total in (("image", 1), ("file", 0), ("text", 0)):
            assert (await gui("entries", kind=kind))["total"] == total
        [note] = (await ai("entries", q="受付 図.png"))["entries"]
        [att] = note["attachments"]
        assert Path(att["file"]).read_bytes() == _png()
        thumb = await ai("attachments", action="get", path=att["path"], thumb=True)
        assert thumb["mime"] == "image/jpeg" and Image.open(io.BytesIO(thumb["image"])).width == 160  # AI には見える画像で届く
        shown = await gui("attachments", action="get", path=att["path"], thumb=True)
        assert shown["mime"] == "image/jpeg" and shown["data_uri"].startswith("data:image/jpeg;base64,")
        assert (await gui("open", path=att["path"]))["file"] == att["file"]  # headless なので起動はしない
        assert (await gui("open"))["file"].endswith(".json")
        assert (await gui("open", path="../../outside.txt"))["code"] == "outside"

        # 取り消しとやり直しでも添付は付いたまま
        assert (await gui("docs", action="undo"))["ok"] and (await gui("entries"))["total"] == 0
        assert (await gui("docs", action="redo"))["ok"]
        assert (await gui("entries"))["entries"][0]["attachments"] == [att]


@pytest.mark.asyncio
async def test_attachments_nobody_sent_become_notes_of_their_own(tmp_path):
    async with running_pad(tmp_path) as (_ai, gui):
        await gui("add", text="箱を作る")
        await gui("attach", files=[_file("残り.txt", b"abc")])
        await _pending(gui, 1)
    # 終わる時に未分類のメモになっている。別に、落ちて残った期限切れの 1 件を置く
    data = next(tmp_path.rglob("boxes")).parent
    (data / "attachments" / "x").mkdir()
    (data / "attachments" / "x" / "前の.txt").write_bytes(b"abc")
    old = datetime.now().astimezone() - timedelta(minutes=10)
    Pending(lambda: data).add("添付", "前の.txt", "attachments/x/前の.txt", old)
    async with running_pad(tmp_path) as (_ai, gui):
        async with asyncio.timeout(20):
            while (await gui("entries"))["total"] < 3:
                await asyncio.sleep(0.1)
        notes = (await gui("entries"))["entries"]
        assert {a["filename"] for n in notes for a in n["attachments"]} == {"残り.txt", "前の.txt"}
        assert notes[-1]["at"] == old.isoformat(timespec="seconds")  # 届いた時刻のメモになる
        assert (await gui("attachments"))["items"] == [] and not list((data / "pending").glob("*.json"))


@pytest.mark.asyncio
async def test_converting_ends_whether_or_not_the_text_could_be_read(tmp_path, monkeypatch):
    box = intake.Intake(FakeApp(tmp_path))
    source = tmp_path / "見積.txt"
    source.write_bytes(b"abc")
    reading = asyncio.Event()

    async def read_all():
        async with asyncio.timeout(10):
            while any(i.converting for i in box.pending.items()):
                await asyncio.sleep(0.01)

    async def slow(_path, _ocr, *, ask_ai):
        await reading.wait()
        return Reading(READ, "# 見積\n\n合計は 100 円")

    monkeypatch.setattr(texts.reading, "read_file", slow)
    await box.take_file(source, "添付")
    [item] = box.pending_view()
    assert item["converting"] and item["summary"] == ""  # 読み取りを待たずに一覧へ出る
    reading.set()
    await read_all()
    [item] = box.pending_view()
    assert not item["converting"] and item["summary"] == "合計は 100 円" and Path(item["converted_file"]).name == "見積.txt.md"

    async def broken(_path, _ocr, *, ask_ai):
        raise RuntimeError("boom")

    monkeypatch.setattr(texts.reading, "read_file", broken)
    await box.take_file(source, "添付")
    await read_all()
    last = box.pending_view()[-1]
    assert last["filename"] == "見積_1.txt" and not last["converting"] and last["converted_file"] == ""


def test_a_taken_item_survives_until_the_note_is_written(tmp_path):
    def box() -> Pending:
        p = Pending(lambda: tmp_path)
        p.restore()
        return p

    first = box()
    first.add("添付", "a.txt", "attachments/d/a.txt", datetime.now().astimezone())
    taken = first.take()
    assert first.items() == [] and box().items() == taken  # 書く前に落ちても戻る
    first.release(taken)
    assert first.items() == taken
    first.commit(first.take())
    assert box().items() == []


@pytest.mark.parametrize(("platform", "command"), [("win32", None), ("darwin", "open"), ("linux", "xdg-open")])
def test_opening_uses_the_default_app_of_each_os(tmp_path, monkeypatch, platform, command):
    started = []
    monkeypatch.setattr(A.sys, "platform", platform)
    monkeypatch.setattr(A.os, "startfile", lambda target: started.append([target]), raising=False)
    monkeypatch.setattr(A.subprocess, "run", lambda args, **_kw: started.append(args))
    target = tmp_path / "a.txt"
    A.open_in_os(target)
    assert started == [[command, str(target)] if command else [target]]

    def refuse(*_a, **_kw):
        raise OSError("関連付けがありません")

    monkeypatch.setattr(A.os, "startfile", refuse, raising=False)
    monkeypatch.setattr(A.subprocess, "run", refuse)
    with pytest.raises(AttachmentError) as e:
        A.open_in_os(target)
    assert e.value.code == "open_failed" and "関連付け" in str(e.value)


def test_names_contents_and_places_that_are_refused(tmp_path):
    assert safe_filename(r"C:\x\a<b>.png") == "a_b_.png"
    assert safe_filename("あ" * 300 + ".pdf").endswith(".pdf")
    for bad, code in (("", "bad_base64"), ("!!", "bad_base64"), ("A" * (BYTES_MAX * 4 // 3 + 100), "too_large")):
        with pytest.raises(AttachmentError) as e:
            decode(bad)
        assert e.value.code == code
    files = Attachments(lambda: tmp_path / "data")
    (tmp_path / "data").mkdir()
    (tmp_path / "outside.txt").write_text("x")
    (tmp_path / "data" / "a.txt").write_text("x")
    for path, code in (("../outside.txt", "outside"), (str(tmp_path / "outside.txt"), "outside"), ("none.txt", "not_found"), ("", "not_found")):
        with pytest.raises(AttachmentError) as e:
            files.resolve(path)
        assert e.value.code == code
    with pytest.raises(AttachmentError) as e:
        files.content("a.txt", thumb=True, max_edge=160)
    assert e.value.code == "not_image"


def test_thumbnails_keep_transparency_and_stay_in_range(tmp_path):
    files = Attachments(lambda: tmp_path)
    (tmp_path / "t.png").write_bytes(_png("RGBA", (4000, 1000)))
    for edge, width in ((160, 160), (9999, 1024), (1, 16)):
        mime, raw = files.content("t.png", thumb=True, max_edge=edge)
        assert mime == "image/png" and Image.open(io.BytesIO(raw)).width == width


def test_the_ai_gets_every_picture_in_a_form_it_can_take(tmp_path, monkeypatch):
    files = Attachments(lambda: tmp_path)
    (tmp_path / "a.png").write_bytes(_png())
    Image.new("RGB", (4000, 3000), "red").save(tmp_path / "b.bmp")
    assert files.content("a.png", thumb=False, max_edge=0, for_ai=True) == ("image/png", _png())
    mime, raw = files.content("b.bmp", thumb=False, max_edge=0, for_ai=True)
    assert mime == "image/jpeg" and Image.open(io.BytesIO(raw)).width == 2000
    monkeypatch.setattr(A, "_AI_BYTES_MAX", 10)
    assert files.content("a.png", thumb=False, max_edge=0, for_ai=True)[0] == "image/jpeg"


def test_the_summary_is_the_first_line_of_the_body():
    assert summarize("# 見出し\n\n```python\n- 一行目\n二行目") == "一行目"
    assert summarize("あ" * 61) == "あ" * 60 + "…"
    assert summarize("# 見出しだけ\n---") == ""


def test_a_note_can_hold_only_attachments():
    assert S.kinds_of({"attachments": [{"filename": "a.pdf"}, {"filename": "b.PNG"}]}) == ["image", "file"]
    att = {"label": "添付", "filename": "a.txt", "path": "attachments/d/a.txt"}
    doc, applied, failures = B.apply(B.empty(), [{"action": "add_entry", "text": "", "attachments": [att]}])
    assert not failures and doc["entries"][0]["attachments"] == [att] and "a.txt" in B.describe(applied)
    _, _, [refused] = B.apply(doc, [{"action": "update_entry", "id": applied[0]["id"], "attachments": []}])
    assert "後から" in refused.reason
    assert json.loads(json.dumps(doc)) == B.load(json.dumps(doc).encode())
