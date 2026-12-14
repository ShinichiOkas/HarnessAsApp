"""Which board revision an outside file was written from.

Somebody who rewrites a document file worked from a copy, and that copy may be older than the board. Comparing
the file with the latest revision would read "did not know about the person's edit" as "undid the person's edit".
So every later change by somebody else is tested on its own: is the file closer to the board just before that
change, or to the board just after it? Differences that have nothing to do with the change count on both sides
and cancel out. A file that resembles neither was written afresh: it applies, and what it replaced is reported.

The AI's own tool edits are not protected: the outside writer is usually the same AI, or a person deleting in an
editor what the AI wrote.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from ._types import (
    AUTHOR_LABELS,
    OPEN_SUMMARY,
    WILDCARD_KEY,
    ApplyResult,
    Author,
    Change,
    Doc,
    Refusal,
    Stale,
    WhiteboardSpec,
)

_NAMED_MAX = 3
_CHANGES_MAX = 100  # how many changes to test before giving up; normally the newest one settles it


@dataclass(frozen=True)
class Origin:
    """`revision` is the last one the writer can have known."""

    revision: int
    unseen: tuple[Change, ...] = ()  # changes by others the writer did not know, oldest first
    unsure: tuple[Change, ...] = ()  # changes by others the file neither keeps nor undoes


@dataclass(frozen=True)
class OutsideMerge:
    """What `Board.merge_outside` did. `result` is None if the app has no usable `diff`.

    `overwritten` then lists the changes a whole replace would put at risk.
    """

    base_revision: int
    result: ApplyResult | Stale | Refusal | None
    kept: tuple[Change, ...] = ()
    overwritten: tuple[Change, ...] = ()

    def message(self) -> str:
        """What the person and the AI have to know; empty if the outside change simply applied."""
        parts: list[str] = []
        if self.kept:
            parts.append(
                f"外のファイルは古い写しをもとに書かれていたので、その後の変更は残しました（{_names(self.kept)}）。"
                "元に戻すつもりだったなら、盤の操作か履歴から戻してください。"
            )
        dropped, failures = getattr(self.result, "dropped", ()), getattr(self.result, "failures", ())
        if dropped or failures:
            parts.append(
                f"外の書き換えのうち {len(dropped) + len(failures)} 件は、アプリ側の変更とぶつかったので当てていません。"
            )
        if self.overwritten:
            parts.append(
                f"外の書き換えが、先にあった変更を上書きしました（{_names(self.overwritten)}）。"
                f"前の内容は履歴の rev {self.overwritten[-1].revision} にあります。"
            )
        return "".join(parts)


def _names(changes: tuple[Change, ...]) -> str:
    named = [f"rev {c.revision} {AUTHOR_LABELS.get(c.by, c.by)}: {c.summary}" for c in changes[-_NAMED_MAX:]]
    more = len(changes) - len(named)
    return "、".join(named) + (f"、ほか {more} 件" if more else "")


def file_bytes(spec: WhiteboardSpec, doc: Doc, path: str | None) -> bytes:
    layer: Any = getattr(spec.dump_fn, "file_layer", None)
    return layer.to_file(doc, path=path)[0] if layer is not None else spec.dump_fn(doc)


def distance(spec: WhiteboardSpec, base: Doc, outside: Doc, path: str | None) -> int:
    """How much has to change to get from `base` to `outside`: the content of the ops, or file lines without `diff`."""
    if spec.diff is not None:
        return sum(_weight({k: v for k, v in op.items() if k != "action"}) for op in spec.diff(base, outside))
    a, b = _unlike_lines(file_bytes(spec, base, path), file_bytes(spec, outside, path))
    return len(a) + len(b)


def same_writer(spec: WhiteboardSpec, last: Doc, base: Doc, outside: Doc, path: str | None) -> bool:
    """Whether `outside` goes on from `last`, the same writer's previous file, rather than from `base`."""

    def letters(doc: Doc) -> int:
        a, b = ("\n".join(part) for part in _unlike_lines(file_bytes(spec, doc, path), file_bytes(spec, outside, path)))
        return len(a) + len(b) - 2 * sum(m.size for m in SequenceMatcher(None, a, b).get_matching_blocks())

    return letters(last) <= letters(base)


def _unlike_lines(a: bytes, b: bytes) -> tuple[list[str], list[str]]:
    x, y = (data.decode("utf-8", "replace").splitlines() for data in (a, b))
    left: tuple[list[str], list[str]] = ([], [])
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
        if tag != "equal":
            left[0].extend(x[i1:i2])
            left[1].extend(y[j1:j2])
    return left


def _weight(value: Any) -> int:
    if isinstance(value, dict):
        return sum(map(_weight, value.values()))
    if isinstance(value, (list, tuple)):
        return sum(map(_weight, value))
    return max(1, len(value.splitlines())) if isinstance(value, str) else 1


def touches_change(keys: frozenset[str], change: Change) -> bool:
    """Whether an op with these keys is about something `change` also changed (an inserted paragraph has no key)."""
    return not change.keys or (bool(keys) and (WILDCARD_KEY in change.keys or not keys.isdisjoint(change.keys)))


def protected(change: Change, by: Author) -> bool:
    """Not the writer's own, the AI's, or what the file already held when it was created or opened."""
    return change.by not in (by, "agent") and change.revision > 1 and change.summary != OPEN_SUMMARY


def find_origin(
    spec: WhiteboardSpec,
    outside: Doc,
    latest: int,
    changes: Mapping[int, Change],
    doc_at: Callable[[int], Doc | None],
    *,
    by: Author,
    path: str | None,
) -> Origin:
    """Walk back from `latest` until a change by somebody else turns out to be known to the writer."""
    unseen: list[Change] = []
    unsure: list[Change] = []
    empty = spec.empty()
    from_nothing = distance(spec, empty, outside, path)
    for r in range(latest, 1, -1):
        c = changes.get(r)
        if c is None:
            break  # pruned history: nothing older can be judged
        if not protected(c, by):
            continue
        if len(unseen) + len(unsure) >= _CHANGES_MAX:
            break
        before, after = doc_at(r - 1), doc_at(r)
        if before is None or after is None:
            break
        d_before, d_after = distance(spec, before, outside, path), distance(spec, after, outside, path)
        if d_after < d_before:
            break
        # Only a file that shares something with `before` can be a copy of it. An empty `before` has nothing to share.
        is_copy = d_before == 0 or d_before < from_nothing or (not unsure and distance(spec, empty, before, path) == 0)
        (unseen if is_copy and d_before < d_after else unsure).insert(0, c)
    if unseen:
        first = unseen[0].revision
        return Origin(first - 1, tuple(unseen), tuple(c for c in unsure if c.revision < first))
    return Origin(latest, (), tuple(unsure))
