"""`comp_sdk.text_index`: what is read again, what is found, and which files it opens."""
from __future__ import annotations

import sqlite3

import pytest

from comp_sdk import ToolRefused
from comp_sdk.text_index import Item, TextIndex, split_text

#: The tables as comp-note made them before the index moved into the SDK.
OLD_TABLES = """
CREATE TABLE folders (folder_key TEXT PRIMARY KEY, folder_path TEXT NOT NULL, last_scan TEXT,
    total INTEGER NOT NULL DEFAULT 0, indexed INTEGER NOT NULL DEFAULT 0, pending INTEGER NOT NULL DEFAULT 0,
    error INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'not_started', error_msg TEXT);
CREATE TABLE files (id INTEGER PRIMARY KEY AUTOINCREMENT, folder_key TEXT NOT NULL, rel_path TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL, error_msg TEXT, UNIQUE(folder_key, rel_path));
CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, file_id INTEGER NOT NULL, folder_key TEXT NOT NULL,
    rel_path TEXT NOT NULL, chunk_index INTEGER NOT NULL, start_line INTEGER NOT NULL, end_line INTEGER NOT NULL,
    text TEXT NOT NULL, token_len INTEGER NOT NULL, FOREIGN KEY(file_id) REFERENCES files(id) ON DELETE CASCADE);
CREATE TABLE postings (token TEXT NOT NULL, chunk_id INTEGER NOT NULL, tf INTEGER NOT NULL,
    PRIMARY KEY(token, chunk_id), FOREIGN KEY(chunk_id) REFERENCES chunks(id) ON DELETE CASCADE);
INSERT INTO folders VALUES ('docs', 'C:/docs', '2026-12-01T09:00:00+09:00', 1, 1, 0, 0, 'ready', NULL);
INSERT INTO files VALUES (1, 'docs', 'a.md', 111, 12, 'indexed', NULL);
INSERT INTO chunks VALUES (1, 1, 'docs', 'a.md', 1, 1, 1, '予算の話', 3);
INSERT INTO postings VALUES ('予算', 1, 1), ('算の', 1, 1), ('の話', 1, 1);
"""


class Source:
    """Texts that remember which of them were read."""

    def __init__(self, **texts: str | Exception) -> None:
        self.texts, self.stamps, self.read_keys = texts, dict.fromkeys(texts, 1), []

    def put(self, key: str, text: str | Exception) -> None:
        self.texts[key] = text
        self.stamps[key] = self.stamps.get(key, 0) + 1

    def items(self) -> list[Item]:
        def reader(key):
            def read() -> str:
                self.read_keys.append(key)
                if isinstance(self.texts[key], Exception):
                    raise self.texts[key]
                return self.texts[key]
            return read

        return [Item(key, (self.stamps[key], 0), reader(key)) for key in self.texts]

    def taken(self) -> list[str]:
        keys, self.read_keys = sorted(self.read_keys), []
        return keys


@pytest.fixture
def index(tmp_path):
    made = TextIndex(tmp_path / "deep" / "index.sqlite3")
    yield made
    made.close()


def found(index: TextIndex, query: str, *groups: str, **kw) -> list[str]:
    return [hit.key for hit in index.search(query, groups=groups, **kw)]


def test_only_new_changed_and_failed_items_are_read(index):
    src = Source(a="予算の話", b="会議の話", c=ValueError("読めない"))
    status = index.update("docs", src.items())
    assert (status.total, status.indexed, status.error) == (3, 2, 1) and src.taken() == ["a", "b", "c"]
    assert index.status("docs") == status and index.item_statuses("docs") == {"a": "indexed", "b": "indexed", "c": "error"}

    src.put("b", "旅行の話")
    src.put("d", "猫の話")
    src.texts["c"] = "直った話"  # the same stamp, but it failed last time
    index.update("docs", src.items())
    assert src.taken() == ["b", "c", "d"]
    assert found(index, "会議", "docs") == [] and found(index, "旅行", "docs") == ["b"]

    del src.texts["a"]
    assert index.update("docs", src.items()).total == 3
    assert src.taken() == [] and found(index, "予算", "docs") == []
    index.update("docs", src.items(), full=True)
    assert src.taken() == ["b", "c", "d"]


def test_item_of_a_text_in_memory_changes_with_its_content():
    assert Item.of("a", "同じ").stamp == Item.of("a", "同じ").stamp != Item.of("a", "違う").stamp


def test_search_stays_in_the_groups_and_leaves_out_what_the_app_says(index):
    for group in ("x", "y"):
        index.update(group, Source(one="予算 予算 レビュー", two="予算").items())
    assert {(h.group, h.key) for h in index.search("予算", groups=["x"])} == {("x", "one"), ("x", "two")}
    assert found(index, "予算", "x", "y", keep=lambda group, key: (group, key) == ("y", "two")) == ["two"]
    assert len(found(index, "予算", "x", "y", top_k=3)) == 3
    assert found(index, "予算") == found(index, "、。", "x") == found(index, "無い語", "x") == []
    index.remove("x")
    assert found(index, "予算", "x") == [] and index.status("x") is None and len(found(index, "予算", "y")) == 2


def test_an_index_from_before_the_version_was_recorded_is_used_as_it_is(tmp_path):
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.executescript(OLD_TABLES)
    conn.close()
    index = TextIndex(path)
    assert found(index, "予算", "docs") == ["a.md"]

    def read() -> str:
        raise AssertionError("an unchanged item was read again")

    assert index.update("docs", [Item("a.md", (111, 12), read)]).indexed == 1
    assert found(index, "予算", "docs") == ["a.md"]
    index.close()


def test_an_index_from_a_newer_version_is_refused_and_untouched(tmp_path):
    path = tmp_path / "newer.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version=99")
    conn.close()
    before = path.read_bytes()
    with pytest.raises(ToolRefused):
        TextIndex(path).search("予算", groups=["docs"])
    assert path.read_bytes() == before


def test_split_at_headings_and_blank_lines():
    text = "短い段落\n\n次の段落\n# 見出し\n本文\n"
    assert [(c.start_line, c.end_line, c.text) for c in split_text(text, target_chars=1)] == [
        (1, 1, "短い段落"), (3, 3, "次の段落"), (4, 5, "# 見出し\n本文"),
    ]
    assert len(split_text(text)) == 1
