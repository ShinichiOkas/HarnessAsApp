"""How the SDK stores the content of each revision, without starting a process."""
from __future__ import annotations

import json
import logging
import random
from types import SimpleNamespace

import pytest

from comp_sdk import _history as H
from comp_sdk._board import Board
from comp_sdk._ports import Pulse, SystemClock
from comp_sdk._types import Home, WhiteboardSpec


def _doc(n: int) -> bytes:
    return json.dumps([f"メモ {i} " + "あ" * 200 for i in range(n)], ensure_ascii=False).encode()


def _edits(count: int) -> list[bytes]:
    """Versions of a large document: a note added at the end, or one changed somewhere in the middle."""
    rng, data, out = random.Random(1), _doc(200), []
    for k in range(count):
        at = len(data) - 1 if k % 2 else rng.randrange(1, len(data) - 100)
        data = data[:at] + f"<{k}>".encode() + data[at + (k % 7):]
        out.append(data)
    return out


def test_every_version_reads_back_and_small_edits_stay_small(tmp_path):
    versions = _edits(130)
    files = H.VersionFiles(tmp_path)
    for r, data in enumerate(versions, 1):
        files.write(r, data)
    assert [H.read_version(tmp_path, r) for r in range(1, 131)] == versions
    assert len(list(tmp_path.glob("*.json"))) == 3  # 1, 52, 103
    assert sum(p.stat().st_size for p in tmp_path.iterdir() if p.is_file()) < 4 * len(versions[0])


def test_small_documents_and_rewrites_are_stored_whole(tmp_path):
    files = H.VersionFiles(tmp_path)
    for r, data in enumerate([b"[1]", b"[1,2]", _doc(200), _doc(200)[::-1]], 1):
        files.write(r, data)
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["1.json", "2.json", "3.json", "4.json"]


def test_pruning_keeps_what_the_remaining_versions_need(tmp_path):
    versions = _edits(120)
    files = H.VersionFiles(tmp_path)
    for r, data in enumerate(versions, 1):
        files.write(r, data)
    keep = set(range(70, 121))
    H.remove_versions(tmp_path, keep)
    assert all(H.read_version(tmp_path, r) == versions[r - 1] for r in keep)
    assert H.read_version(tmp_path, 51) is None and not (tmp_path / "1.json").exists()
    H.remove_versions(tmp_path, {119, 120})  # what was only needed by the pruned ones goes too
    assert not (tmp_path / "1.json").exists() and H.read_version(tmp_path, 120) == versions[119]


def test_a_failed_write_and_a_damaged_file_never_give_wrong_content(tmp_path, monkeypatch):
    versions = _edits(5)
    files = H.VersionFiles(tmp_path)
    files.write(1, versions[0])
    with monkeypatch.context() as m:
        m.setattr(H, "_replace", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            files.write(2, versions[1])
    files.write(3, versions[2])
    files.write(4, versions[3])
    assert (tmp_path / "3.json").exists() and H.read_version(tmp_path, 4) == versions[3]
    (tmp_path / "3.json").write_bytes(b"x" + versions[2][1:])
    assert H.read_version(tmp_path, 4) is None


@pytest.mark.asyncio
async def test_history_saved_whole_by_an_older_sdk_goes_on(tmp_path):
    def append(doc, ops):
        doc["rows"] += [op["row"] for op in ops]
        return doc, ops, []

    spec = WhiteboardSpec(format="t/1", suffix=".json", empty=lambda: {"rows": []}, apply=append, touches=lambda _d, _o: {"rows"})
    app = SimpleNamespace(data_dir=tmp_path, id="t", logger=logging.getLogger("t"))

    def board() -> Board:
        return Board(app, spec, pulse=Pulse(), clock=SystemClock())

    start = {"metadata": {"doc_id": "0123456789ab"}, "rows": ["あ" * 200] * 200}
    old = board()
    home = Home("scratchpad", str(tmp_path))
    snap = await old.open(start, name="t", path=None, home=home, by="human")
    await old.apply([{"action": "add", "row": "一"}], snap.revision, by="human")
    hist = old.history_dir(snap.doc_id)
    for r in (1, 2):  # the old layout: every revision whole
        data = H.read_version(hist, r)
        (hist / f"{r}.patch").unlink(missing_ok=True)
        (hist / f"{r}.json").write_bytes(data)

    new = board()
    again = await new.open(old.snapshot().doc, name="t", path=None, home=home, by="human")
    assert again.revision == 2  # the same content is recognised
    for row in "二三":
        await new.apply([{"action": "add", "row": row}], new.snapshot().revision, by="human")
    assert (hist / "4.patch").exists()
    assert [len(board_doc["rows"]) for board_doc in map(new.doc_at, (1, 2, 3, 4))] == [200, 201, 202, 203]
