"""`app.artifacts` (outside changes of artifact files) and `comp_sdk.files` (whole-file writes and exports)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path

import pytest

from comp_sdk import ArtifactWatch, ToolRefused, files


@pytest.fixture
def watch() -> ArtifactWatch:
    return ArtifactWatch(logging.getLogger("test.artifacts"))


@pytest.fixture
def book(tmp_path) -> Path:
    path = tmp_path / "book.bin"
    path.write_bytes(b"first")
    return path


def outside(path: Path, data: bytes) -> None:
    before = path.stat().st_mtime_ns
    path.write_bytes(data)
    os.utime(path, ns=(before + 10**9, before + 10**9))  # a later write, whatever the clock's resolution


def test_only_a_change_after_the_first_read_counts(watch, book):
    assert not watch.changed(book)
    assert watch.accept(watch.look(book)) is False
    outside(book, b"second")
    assert watch.changed(book)
    assert watch.accept(watch.look(book)) is True
    assert not watch.changed(book)


def test_a_change_while_reading_is_noticed_afterwards(watch, book):
    look = watch.look(book)
    outside(book, b"changed during the read")
    watch.accept(look)
    assert watch.changed(book)


def test_the_apps_own_write_is_not_an_outside_change_but_does_not_hide_one(watch, book):
    watch.accept(watch.look(book))
    with watch.writing(book):
        outside(book, b"mine")
    assert not watch.changed(book)

    outside(book, b"theirs")
    with watch.writing(book):
        outside(book, b"mine again")
    assert watch.changed(book)


def test_a_failed_write_and_a_missing_file(watch, book):
    watch.accept(watch.look(book))
    with pytest.raises(OSError), watch.writing(book):
        outside(book, b"half")
        raise OSError("disk full")
    assert watch.changed(book)
    book.unlink()
    assert not watch.changed(book)
    assert watch.accept(watch.look(book)) is False


def test_check_waits_while_busy_and_retries_a_half_written_file(watch, book):
    seen: list[bytes] = []

    def read() -> None:
        look = watch.look(book)
        data = book.read_bytes()
        if data == b"half":
            raise ValueError("truncated")
        seen.append(data)
        watch.accept(look)

    read()
    assert watch.check(book, read) is False
    outside(book, b"half")
    assert watch.check(book, read, busy=True) is False
    assert watch.check(book, read) is False and watch.changed(book)
    outside(book, b"whole")
    assert watch.check(book, read) is True
    assert seen == [b"first", b"whole"] and watch.check(book, read) is False


@pytest.mark.asyncio
async def test_follow_picks_up_outside_changes_and_backs_off_from_an_unreadable_file(watch, book):
    tries: list[bytes] = []
    good = asyncio.Event()

    async def read() -> None:
        look = watch.look(book)
        tries.append(book.read_bytes())
        if tries[-1] == b"half":
            raise ValueError("truncated")
        watch.accept(look)
        good.set()

    task = asyncio.create_task(watch.follow(lambda: book, read, every=0.01))
    try:
        await asyncio.sleep(0.1)
        assert tries == []  # the first sight is not a change
        outside(book, b"half")
        await asyncio.sleep(0.5)
        assert 1 <= len(tries) <= 6  # some 30 rounds have passed
        outside(book, b"whole")
        await asyncio.wait_for(good.wait(), 2)
        assert tries[-1] == b"whole"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_follow_backs_off_when_a_change_is_read_but_not_accepted(watch, book):
    reads: list[int] = []

    async def read() -> None:
        reads.append(1)

    watch.accept(watch.look(book))
    outside(book, b"second")
    task = asyncio.create_task(watch.follow(lambda: book, read, every=0.01))
    await asyncio.sleep(0.5)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert 1 <= len(reads) <= 6  # not once a round
    assert watch.changed(book)


def test_write_atomic_keeps_the_old_file_after_a_failure(tmp_path, monkeypatch):
    target = tmp_path / "new folder" / "record.json"
    files.write_json(target, {"名": 1})
    assert json.loads(target.read_text(encoding="utf-8")) == {"名": 1}

    def refuse(*_args):
        raise PermissionError("locked")

    monkeypatch.setattr(files.os, "replace", refuse)
    monkeypatch.setattr(files, "_REPLACE_WAIT_S", 0)
    with pytest.raises(PermissionError):
        files.write_json(target, {"名": 2})
    with pytest.raises(ToolRefused, match="書き出せませんでした"):
        files.write_export(target, b"x")
    assert json.loads(target.read_text(encoding="utf-8")) == {"名": 1}
    assert [p.name for p in target.parent.iterdir()] == ["record.json"]


def test_export_target(tmp_path):
    assert files.export_target(f'"{tmp_path / "a"}"', ".pptx") == tmp_path / "a.pptx"
    assert files.export_target(str(tmp_path / "a.PPTX"), ".pptx").name == "a.PPTX"
    (tmp_path / "dir.md").mkdir()
    for bad in ("", "a.md", f"{tmp_path}\\a\x00.md", str(tmp_path / "dir.md")):
        with pytest.raises(ToolRefused):
            files.export_target(bad, ".md")


@pytest.mark.parametrize("name,stem", [
    ("企画: A/B", "企画_ A_B"), ("..", "deck"), ("///", "deck"), (None, "deck"), ("CON", "_CON"), ("x" * 200, "x" * 80),
])
def test_safe_stem(name, stem):
    assert files.safe_stem(name, "deck") == stem


def test_replacing_changes_nothing_when_the_block_fails(tmp_path):
    target = tmp_path / "one" / "a.bin"
    target.parent.mkdir()
    target.write_bytes(b"old")
    with pytest.raises(ValueError), files.replacing(target) as tmp:
        tmp.write_bytes(b"half")
        raise ValueError
    assert target.read_bytes() == b"old" and [p.name for p in target.parent.iterdir()] == ["a.bin"]
    with files.replacing(target) as tmp:
        tmp.write_bytes(b"new")
    assert target.read_bytes() == b"new" and [p.name for p in target.parent.iterdir()] == ["a.bin"]


def test_keep_generation_keeps_the_newest_copies_of_that_file_only(tmp_path):
    book, history = tmp_path / "表[1].xlsx", tmp_path / "history"
    assert files.keep_generation(book, history, keep=2) is None and not history.exists()
    history.mkdir()
    (history / "別.xlsx").write_bytes(b"other")
    copies = []
    for n in range(4):
        book.write_bytes(b"%d" % n)
        copies.append(files.keep_generation(book, history, keep=2))
    assert [c.read_bytes() for c in copies if c.is_file()] == [b"2", b"3"]
    assert (history / "別.xlsx").is_file()
