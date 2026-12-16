"""comp-pad のスクリーンショットの見張り・設定・画像の文字の読み取り。

見張るのは一時フォルダーに置いた自作の画像だけ。OS の本物の保存先は、場所を決める関数の返りも見ない。
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from comp_pad_app import intake, screenshots, texts
from comp_pad_app.reading import READ
from comp_pad_app.reading.result import Reading
from comp_pad_app.screenshots import Record, Watcher
from comp_pad_app.settings import BadSetting, Settings
from test_pad_attachments import FakeApp
from test_pad_e2e import running_pad


def shoot(path: Path, *, minutes_ago: float = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (320, 120), "white")
    ImageDraw.Draw(image).text((10, 10), path.stem, "black")
    image.save(path, "PNG")
    if minutes_ago:
        then = time.time() - minutes_ago * 60
        os.utime(path, (then, then))
    return path


async def until(ready, timeout: float = 20):
    async with asyncio.timeout(timeout):
        while not (got := await ready()):
            await asyncio.sleep(0.05)
        return got


# ------------------------------------------------------------ 通し
@pytest.mark.asyncio
async def test_a_screenshot_is_read_by_the_ai_sent_and_found_and_never_comes_twice(tmp_path):
    shots, home = tmp_path / "shots", tmp_path / "home"
    shoot(shots / "古い.png", minutes_ago=60)
    shoot(shots / "直前.png", minutes_ago=2)
    env = {"COMP_PAD_WATCH_DIR": str(shots)}

    async with running_pad(home, **env) as (ai, gui):
        async def pending(count: int):
            async def ready():
                items = (await gui("attachments"))["items"]
                return len(items) == count and not any(i["converting"] for i in items) and items
            return await until(ready)

        # ホストが起動し、AI や人が使っただけでは見張らない。窓が開くと始まる
        await ai("read")
        await gui("add", text="箱を作る")
        await ai("listen", timeout=1)
        await ai("reply", message="見ました")
        await asyncio.sleep(1.5)
        assert (await gui("attachments"))["items"] == []
        opened = await gui("opened")
        assert opened["watch"] and opened["watching"] and opened["folders"] == [{"path": str(shots), "exists": True}]
        [recent] = await pending(1)
        assert (recent["label"], recent["filename"]) == ("スクリーンショット", "直前.png")

        # 待ち受けている AI に画像が届き、読んだ文字を書き戻せる
        waiting = asyncio.create_task(ai("listen", timeout=20))
        await until(lambda: _listening(gui))
        shoot(shots / "図 1.png")
        asked = (await waiting)["requests"][0]["text"]
        path = next(i["path"] for i in (await gui("attachments"))["items"] if i["converting"])
        assert f'path="{path}"' in asked and path.endswith("図 1.png")
        got = await ai("attachments", action="get", path=path)
        assert got["image"] == (shots / "図 1.png").read_bytes() and "write_text" in got["unread"]
        assert (await ai("attachments", action="write_text", path=path, text="# 設定\n\nプロキシの例外リスト"))["waiting"] == []
        item = (await pending(2))[1]
        assert item["summary"] == "プロキシの例外リスト"

        # 2 枚目。前の 1 枚に答えた後の、待ち受けていない間に撮っても、次の待ち受けで受け取れる
        shoot(shots / "図 2.png")
        path = await until(lambda: _converting(gui))
        asked = (await ai("listen", timeout=20))["requests"][0]["text"]
        assert f'path="{path}"' in asked and path.endswith("図 2.png")
        assert (await ai("attachments", action="get", path=path))["image"] == (shots / "図 2.png").read_bytes()
        assert (await ai("attachments", action="write_text", path=path, text="社内の例外の一覧"))["ok"]
        assert [i["summary"] for i in await pending(3)][1:] == ["プロキシの例外リスト", "社内の例外の一覧"]

        sent = await gui("add", text="")
        assert sent["ok"] and (await gui("attachments"))["items"] == []
        heard = await ai("listen", timeout=5)
        assert "図 1.png" in heard["requests"][0]["text"] and "プロキシの例外リスト" in heard["requests"][0]["text"]
        [note] = (await gui("entries", q="例外リスト"))["entries"]
        assert note["id"] == sent["id"] and note["matches"][0]["where"] == "ocr"

        assert not (await gui("settings", values={"watch": False}))["watching"]
        shoot(shots / "止めている間.png")
        await asyncio.sleep(1.5)
        assert (await gui("settings", values={"watch": True}))["watching"]
        await asyncio.sleep(1.5)
        assert (await gui("attachments"))["items"] == []  # 止めている間の物は、後から取り込まない

    shoot(shots / "終わった後.png")
    async with running_pad(home, **env) as (_ai, gui):
        await gui("opened")
        await until(lambda: _names(gui, ["終わった後.png"]))
        await asyncio.sleep(1.5)
        assert await _names(gui, ["終わった後.png"])
        assert (await gui("entries", kind="image"))["total"] == 1


async def _listening(gui) -> bool:
    return (await gui("read"))["agent"]["listening"]


async def _converting(gui) -> str:
    return next((i["path"] for i in (await gui("attachments"))["items"] if i["converting"]), "")


async def _names(gui, expected: list[str]) -> bool:
    return [i["filename"] for i in (await gui("attachments"))["items"]] == expected


# ------------------------------------------------------------ 見張り
@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(screenshots, "EVERY", 0.02)


@pytest.fixture
def watch(tmp_path, fast):
    """`async with watch(フォルダー…) as got` の間に取り込まれた名前が got に並ぶ。`await got.settle()` で今ある分を待つ。"""

    class Got(list):
        async def settle(self) -> None:
            """もう 2 周見回り、見つけた物を取り込み終えるまで。"""
            goal = self.rounds + 2

            async def ready():
                return self.rounds >= goal and not self.watcher._arriving

            await until(ready)

    @asynccontextmanager
    async def run(*folders: Path, fail: str = "", **kw):
        got = Got()
        got.rounds = 0

        async def take(path: Path) -> bool:
            if path.name == fail:
                raise RuntimeError("boom")
            got.append(path.name)
            return True

        w = got.watcher = Watcher(lambda: tmp_path / "data", take)
        look = w._look

        def counted(*args):
            found = look(*args)
            got.rounds += 1
            return found

        w._look = counted
        w.start(list(folders) or [tmp_path / "shots"], **kw)
        await got.settle()
        try:
            yield got
        finally:
            await w.finish()

    return run


@pytest.mark.asyncio
async def test_new_and_renamed_pngs_come_once_and_nothing_else_does(tmp_path, watch):
    shots = tmp_path / "shots"
    shoot(shots / "前からある.png", minutes_ago=60)
    async with watch() as got:
        shoot(shots / "a.png")
        (shots / "memo.txt").write_text("x")
        (shots / "folder.png").mkdir()
        shoot(shots / "snip.png").replace(shots / "b.PNG")  # 一時名で書いてから名前を変えるアプリ
        (shots / "c.tmp").write_bytes(b"x")
        (shots / "c.tmp").replace(shots / "c.png")
        await got.settle()
        shoot(shots / "a.png")  # 書き直しでは、もう一度は来ない
        await got.settle()
    assert sorted(set(got) - {"snip.png"}) == ["a.png", "b.PNG", "c.png"] and got.count("a.png") == 1


@pytest.mark.asyncio
async def test_a_restart_picks_up_only_recent_ones_that_were_not_taken(tmp_path, watch):
    shots = tmp_path / "shots"
    shoot(shots / "古い.png", minutes_ago=11)
    shoot(shots / "直前.png", minutes_ago=5)
    async with watch() as got:
        assert got == ["直前.png"]
    shoot(shots / "留守の間.png", minutes_ago=1)
    async with watch() as got:
        assert got == ["留守の間.png"]
    async with watch() as got:
        assert got == []


@pytest.mark.asyncio
async def test_one_that_could_not_be_taken_is_tried_at_the_next_start(tmp_path, watch):
    shoot(tmp_path / "shots" / "x.png")
    async with watch(fail="x.png") as got:
        shoot(tmp_path / "shots" / "y.png")
        await got.settle()
        assert got == ["y.png"]  # 1 枚の失敗で止まらない
    async with watch() as got:
        assert got == ["x.png"]


@pytest.mark.asyncio
async def test_a_changed_setting_does_not_bring_in_what_was_there(tmp_path, watch):
    shoot(tmp_path / "shots" / "x.png", minutes_ago=0.1)
    async with watch(start_over=True) as got:
        assert got == []


@pytest.mark.asyncio
async def test_a_folder_made_by_the_first_screenshot_is_noticed(tmp_path, watch):
    async with watch(tmp_path / "無い", tmp_path / "shots") as got:
        shoot(tmp_path / "shots" / "初めて.png")
        await got.settle()
        assert got == ["初めて.png"]


@pytest.mark.asyncio
async def test_one_found_just_before_the_end_is_still_taken(tmp_path, fast):
    done, found = [], asyncio.Event()

    async def slow(path: Path) -> bool:
        found.set()
        await asyncio.sleep(0.2)
        done.append(path.name)
        return True

    w = Watcher(lambda: tmp_path / "data", slow)
    w.start([tmp_path / "shots"])
    shoot(tmp_path / "shots" / "x.png")
    await asyncio.wait_for(found.wait(), 20)
    await w.finish()
    assert done == ["x.png"]


@pytest.mark.parametrize("raw", ["not json", "[]", '{"since": "yesterday", "taken": {}}', '{"taken": []}', ""])
def test_a_broken_record_falls_back_to_the_last_ten_minutes(tmp_path, raw):
    (tmp_path / screenshots.FILE).write_text(raw, encoding="utf-8")
    record = Record(lambda: tmp_path)
    record.load()
    assert abs(record.floor() - (datetime.now().astimezone() - timedelta(minutes=10))) < timedelta(seconds=5)


def test_the_record_does_not_grow(tmp_path, monkeypatch):
    record = Record(lambda: tmp_path)
    record.add(tmp_path / "古い.png")
    monkeypatch.setattr(screenshots, "WINDOW", timedelta(0))
    record.add(tmp_path / "今.png")
    assert json.loads((tmp_path / screenshots.FILE).read_text(encoding="utf-8"))["taken"] == {}


# ------------------------------------------------------------ 保存先
@pytest.mark.asyncio
async def test_the_real_folder_is_looked_up_only_when_a_person_opens_a_window(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(intake, "default_folders", lambda: asked.append(1) or [tmp_path / "shots"])
    for mode, chosen, expected in (("headless", {}, 0), ("window", {"COMP_PAD_WATCH_DIR": str(tmp_path)}, 0), ("window", {}, 1)):
        app = FakeApp(tmp_path / "data", **chosen)
        app.ui_mode = mode
        box = intake.Intake(app)
        assert not asked
        await box.opened()
        assert bool(asked) == bool(expected)
        await box._watcher.finish()


def test_windows_is_asked_where_the_pictures_folder_is(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(screenshots, "_known_folder", lambda _id, flags: str(tmp_path / ("元" if flags & 0x400 else "OneDrive")))
    assert screenshots.default_folders() == [
        tmp_path / a / b for a in ("OneDrive", "元") for b in ("Screenshots", "スクリーンショット")]
    monkeypatch.setattr(screenshots, "_known_folder", lambda _id, _flags: "")
    assert screenshots.default_folders() == []


@pytest.mark.parametrize(("platform", "answers", "expected"), [
    ("darwin", {"defaults": "/Users/x/ss"}, ["/Users/x/ss"]),
    ("darwin", {"defaults": "~/ss", "osascript": "/Users/x/Desktop/"}, ["/Users/x/ss"]),
    ("darwin", {"osascript": "/Users/x/Desktop/"}, ["/Users/x/Desktop"]),
    ("darwin", {}, []),
    ("linux", {"xdg-user-dir": "/home/x/画像"}, ["/home/x/画像/Screenshots", "/home/x/画像/スクリーンショット"]),
    ("linux", {}, []),
])
def test_mac_and_linux_are_asked_too(monkeypatch, platform, answers, expected):
    def run(command, **_kw):
        if command[0] not in answers:
            raise FileNotFoundError(command[0])
        return subprocess.CompletedProcess(command, 0, answers[command[0]] + "\n", "")

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(subprocess, "run", run)
    assert screenshots.default_folders() == [Path(p) for p in expected]


# ------------------------------------------------------------ 設定
def test_settings_win_over_the_environment_and_bad_values_change_nothing(tmp_path):
    a, b, env = (str(tmp_path / n) for n in "abe")
    s = Settings(lambda: tmp_path, {"COMP_PAD_WATCH_DIR": env, "COMP_PAD_OCR_ENGINE": "windows"})
    assert s.watching() and s.watch_dirs() == [Path(env)] and s.ocr().engine == "windows"
    s.change({"watch_dir": [a, "  ", b], "ocr_engine": "ndl", "ndlocr_dir": " D:/ndl "})
    assert s.watch_dirs() == [Path(a), Path(b)] and (s.ocr().engine, s.ocr().ndlocr_dir) == ("ndl", "D:/ndl")
    for bad in ({"watch_dir": ["shots"]}, {"watch_dir": a}, {"ocr_engine": "magic"}, {"watch": "no"}, {"watch": False, "x": 1}):
        with pytest.raises(BadSetting):
            s.change(bad)
    assert s.watching() and s.watch_dirs() == [Path(a), Path(b)]
    s.change({"watch_dir": []})
    assert s.watch_dirs() == [Path(env)]


@pytest.mark.parametrize("raw", ['{"watch_dir": 42}', '{"watch_dir": ["relative", 1, null]}', "[]", "壊れ", '{"watch_dir": "  "}'])
def test_a_hand_written_settings_file_that_makes_no_sense_is_ignored(tmp_path, raw):
    (tmp_path / "settings.json").write_text(raw, encoding="utf-8")
    s = Settings(lambda: tmp_path, {"COMP_PAD_WATCH_DIR": str(tmp_path)})
    assert s.watching() and s.watch_dirs() == [tmp_path] and s.ocr().engine == "vision"


# ------------------------------------------------------------ 画像の文字
@pytest.fixture
def box(tmp_path, monkeypatch):
    """Windows の OCR の代わりに「ここで読んだ」と返す。"""
    real = texts.reading.read_file

    async def read_file(path, ocr, *, ask_ai):
        if ask_ai:
            return await real(path, ocr, ask_ai=True)
        return Reading(READ, f"## OCR 抽出テキスト\n\nここで読んだ（{ocr.engine}）\n", ocr.engine)

    monkeypatch.setattr(texts.reading, "read_file", read_file)
    app = FakeApp(tmp_path)
    shoot(tmp_path / "attachments" / "2026-09-01" / "a.png")
    return app, intake.Intake(app)


A_PNG = "attachments/2026-09-01/a.png"


@pytest.mark.asyncio
async def test_without_a_listening_ai_the_image_is_read_here_at_once(box):
    app, i = box
    await i.texts.read(A_PNG)
    assert i.files.text(A_PNG) == "ここで読んだ（vision）" and app.told == []


@pytest.mark.asyncio
async def test_an_ai_that_does_not_answer_is_not_waited_for_again_until_it_listens(box, monkeypatch):
    app, i = box
    monkeypatch.setattr(texts, "ANSWER_WAIT", 0.05)
    app.state = "working"
    await i.texts.read(A_PNG)
    assert i.files.text(A_PNG) == "ここで読んだ（vision）" and len(app.told) == 1
    await i.texts.read(A_PNG)
    assert len(app.told) == 1
    app.state = "listening"
    await i.texts.read(A_PNG)
    assert len(app.told) == 2


@pytest.mark.asyncio
async def test_an_empty_answer_is_read_here_and_a_late_one_replaces_it(box):
    app, i = box
    app.state = "listening"
    reading = asyncio.create_task(i.texts.read(A_PNG))

    async def asked():
        return app.told

    await until(asked)
    assert (await i.texts.write(A_PNG, "  "))["code"] == "empty"
    await reading
    assert i.files.text(A_PNG) == "ここで読んだ（vision）"
    done = await i.texts.write(str(i.files.resolve(A_PNG)), "AI が読んだ")
    assert done["ok"] and i.files.text(A_PNG) == "AI が読んだ"
    [old] = (app.data_dir / "replaced-texts").rglob("*.md")  # 前の文字は残る
    assert "ここで読んだ" in old.read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["読み取りの最中", "頼む直前", "頼めなかった時", "読み直しの最中"])
async def test_what_the_ai_wrote_meanwhile_is_not_replaced(box, monkeypatch, when):
    """取り込みの一覧を見た AI は、頼まれる前に書くことがある。後から終わったアプリの OCR で消さない。"""
    app, i = box
    here = texts.reading.read_file  # アプリの中の OCR の代わり

    async def ai_writes() -> None:
        assert (await i.texts.write(A_PNG, "AI が読んだ"))["ok"]

    async def read_file(path, ocr, *, ask_ai):
        got = await here(path, ocr, ask_ai=ask_ai)
        if when != "頼めなかった時":
            await ai_writes()
        return got

    async def told_nobody(message, **_kw):
        app.told.append(message)
        if when == "頼めなかった時":
            await ai_writes()
        return {"ok": False, "listening": False}

    monkeypatch.setattr(texts.reading, "read_file", read_file)
    monkeypatch.setattr(app, "notify_agent", told_nobody)
    monkeypatch.setattr(texts, "ANSWER_WAIT", 0.05)
    app.state = "listening" if when in ("頼む直前", "頼めなかった時") else ""
    await (i.texts.reread([A_PNG], "windows") if when == "読み直しの最中" else i.texts.read(A_PNG))
    assert i.files.text(A_PNG) == "AI が読んだ"
    if when == "頼む直前":
        assert app.told == []  # もう読めた物を頼まない


@pytest.mark.asyncio
async def test_an_image_read_just_before_the_app_was_killed_is_not_read_again(box):
    app, i = box
    i.pending.add("スクリーンショット", "a.png", A_PNG, datetime.now().astimezone())
    await i.texts.write(A_PNG, "AI が読んだ")  # 「読み取りが終わった」と記録する前に落ちる
    again = intake.Intake(app)
    await again._start()
    await asyncio.sleep(0)
    assert [i.converting for i in again.pending.items()] == [False] and len(again._tasks) == 1  # 期限の見回りだけ
    assert again.files.text(A_PNG) == "AI が読んだ"
    for task in again._tasks:
        task.cancel()


@pytest.mark.asyncio
async def test_a_file_still_being_written_is_waited_for(tmp_path, monkeypatch):
    monkeypatch.setattr(intake, "_STABLE_POLL", 0.05)
    path = tmp_path / "a.png"
    path.write_bytes(b"1")
    waiting = asyncio.create_task(intake.wait_until_stable(path))
    for n in range(2, 12):
        await asyncio.sleep(0.01)
        path.write_bytes(b"1" * n)
        assert not waiting.done()
    assert await waiting
    monkeypatch.setattr(intake, "_STABLE_TIMEOUT", 0.2)
    path.write_bytes(b"")
    assert not await intake.wait_until_stable(path) and not await intake.wait_until_stable(tmp_path / "無い.png")


@pytest.mark.asyncio
async def test_rereading_picks_images_by_day_and_by_missing_text(box, monkeypatch):
    app, i = box
    day = app.data_dir / "attachments"
    shoot(day / "2026-09-02" / "読めている.png").with_name("読めている.png.md").write_text("## OCR 抽出テキスト\n\n議事録", encoding="utf-8")
    shoot(day / "2026-09-02" / "壊れ.png").with_name("壊れ.png.md").write_text("## OCR 抽出テキスト\n\n{'statusCode': 200}", encoding="utf-8")
    (day / "2026-09-02" / "資料.pdf").write_bytes(b"x")
    assert i.texts.unread() == ["attachments/2026-09-02/壊れ.png", A_PNG]
    assert i.texts.unread(date="2026-09-01") == [A_PNG] and i.texts.unread(date="2026-01-01") == []
    assert len(i.texts.unread(everything=True)) == 3
    with pytest.raises(texts.AttachmentError):
        i.texts.unread(date="../..")

    i.settings.change({"ndlocr_dir": "D:/ndl"})
    await i.texts.reread([A_PNG], "ndl")
    assert i.files.text(A_PNG) == "ここで読んだ（ndl）" and "成功 1 件、失敗 0 件" in app.told[-1]

    async def nothing(_path, _ocr, *, ask_ai):
        return Reading("failed", reason="文字がありませんでした")

    monkeypatch.setattr(texts.reading, "read_file", nothing)
    await i.texts.reread([A_PNG], "windows")
    assert i.files.text(A_PNG) == "ここで読んだ（ndl）" and "失敗 1 件 — a.png（文字がありませんでした）" in app.told[-1]


@pytest.mark.asyncio
async def test_the_ai_lists_rereads_and_is_told_what_is_wrong(tmp_path):
    async with running_pad(tmp_path / "home") as (ai, gui):
        from test_pad_attachments import _file, _pending

        out = io.BytesIO()
        Image.new("RGB", (40, 20), "white").save(out, "PNG")
        await gui("attach", files=[_file("白.png", out.getvalue()), _file("a.txt", b"abc")])
        [image, other] = await _pending(gui, 2)
        listed = await ai("attachments", action="unread")
        assert [i["path"] for i in listed["items"]] == [image["path"]] and listed["total"] == 1
        assert (await ai("attachments", action="reread", path=image["path"]))["started"] == 1
        for args, code in (
            ({"action": "write_text", "path": other["path"], "text": "x"}, "not_image"),
            ({"action": "reread", "engine": "vision"}, "bad_engine"),
            ({"action": "unread", "date": "9月"}, "bad_date"),
            ({"action": "get", "path": "../x.png"}, "outside"),
            ({"action": "delete"}, "bad_action"),
        ):
            assert (await ai("attachments", **args))["code"] == code
        assert (await gui("settings", values={"watch_dir": ["shots"]}))["code"] == "bad_setting"
