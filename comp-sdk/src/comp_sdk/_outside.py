"""Which board revision an outside file was written from.

Somebody who rewrites a document file worked from a copy, and that copy may be older than the board. Comparing
the file with the latest revision would read "did not know about the person's edit" as "undid the person's edit".
So every later change is tested on its own: does the file hold what the change took away, or what it put there?
A file that kept less than half of the board was written afresh: it applies, and what it replaced is reported.

The AI's own tool edits are not protected: the outside writer is usually the same AI, or a person deleting in an
editor what the AI wrote.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Container, Mapping
from dataclasses import dataclass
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
_LIKENESS_MAX = 40_000  # pairs of lines to compare by likeness; beyond that only equal lines count
_CHANGES_MAX = 100  # how many revisions to test; normally the newest one settles it


@dataclass(frozen=True)
class Doubt:
    """A change by somebody else that the file may have replaced, and the conflict keys it was about."""

    change: Change
    keys: frozenset[str]
    known: bool = False  # the writer had read it

    def touched_by(self, keys: frozenset[str]) -> bool:
        return WILDCARD_KEY in self.keys or WILDCARD_KEY in keys or not keys.isdisjoint(self.keys)


@dataclass(frozen=True)
class Origin:
    """`revision` is the last one the writer can have known."""

    revision: int
    unseen: tuple[Change, ...] = ()  # changes by others the writer did not know, oldest first
    doubts: tuple[Doubt, ...] = ()  # changes by others the file may have replaced knowingly, oldest first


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


def leaning(spec: WhiteboardSpec, before: Doc, after: Doc, outside: Doc, path: str | None) -> float:
    """Positive if `outside` is nearer to `after` than to `before`, negative if it is the other way round."""
    if _by_ops(spec):
        return _ops_weight(spec, before, outside) - _ops_weight(spec, after, outside)
    b, a, x = (_lines(spec, doc, path) for doc in (before, after, outside))
    gone, new, rest = b - a, a - b, x - (a & b)
    has_gone, has_new = _found(gone, rest), _found(new, rest)
    return (gone.total() - has_gone + has_new) - (new.total() - has_new + has_gone)


def is_copy_of(spec: WhiteboardSpec, base: Doc, outside: Doc, path: str | None) -> bool:
    """Whether `outside` kept more than half of `base`, rather than being written afresh."""
    if _by_ops(spec):
        return _ops_weight(spec, base, outside) < _ops_weight(spec, spec.empty(), outside)
    b, x, nothing = (_lines(spec, doc, path) for doc in (base, outside, spec.empty()))
    return 2 * ((b & x) - nothing).total() > (b - nothing).total()


def is_blank(spec: WhiteboardSpec, doc: Doc, path: str | None) -> bool:
    if _by_ops(spec):
        return _ops_weight(spec, spec.empty(), doc) == 0
    return not _lines(spec, doc, path) - _lines(spec, spec.empty(), path)


def _by_ops(spec: WhiteboardSpec) -> bool:
    """A plain text file is compared by its lines: its ops name paragraph ids, which the file does not hold."""
    return spec.diff is not None and getattr(spec.dump_fn, "file_layer", None) is None


def _ops_weight(spec: WhiteboardSpec, base: Doc, outside: Doc) -> int:
    assert spec.diff is not None
    return sum(_weight({k: v for k, v in op.items() if k != "action"}) for op in spec.diff(base, outside))


def _weight(value: Any) -> int:
    if isinstance(value, dict):
        return sum(map(_weight, value.values()))
    if isinstance(value, (list, tuple)):
        return sum(map(_weight, value))
    return max(1, len(value.splitlines())) if isinstance(value, str) else 1


def _lines(spec: WhiteboardSpec, doc: Doc, path: str | None) -> Counter[str]:
    text = file_bytes(spec, doc, path).decode("utf-8", "replace")
    return Counter(line for line in text.splitlines() if line.strip())


def _found(lines: Counter[str], there: Counter[str]) -> float:
    """How many of `lines` are `there`; a reworded line counts by its likeness if that is more than half."""
    exact = lines & there
    left, others = lines - exact, [_letter_pairs(line) for line in there - exact]
    likeness = 0.0
    if len(left) * len(others) <= _LIKENESS_MAX:
        for line, n in left.items():
            a = _letter_pairs(line)
            best = max((2 * (a & b).total() / (a.total() + b.total()) for b in others), default=0.0)
            likeness += n * best if best > 0.5 else 0.0
    return exact.total() + likeness


def _letter_pairs(line: str) -> Counter[str]:
    return Counter(line[i : i + 2] for i in range(len(line)))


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
    merged: Container[int] = (),
) -> Origin:
    """Walk back from `latest` until a change turns out to be in the file: its writer knew that one and all before.

    `merged` are the revisions that came from outside files: finding one in the file proves nothing.
    """
    unseen: list[Change] = []
    doubts: list[Doubt] = []
    for r in range(latest, max(1, latest - _CHANGES_MAX), -1):
        c = changes.get(r)
        before, after = doc_at(r - 1), doc_at(r)
        if c is None or before is None or after is None or c.summary == OPEN_SUMMARY:
            break  # nothing older can be judged
        if r in merged or c.by == by == "external":
            continue
        mine = protected(c, by)
        lean = leaning(spec, before, after, outside, path)
        if lean > 0:
            if mine:
                doubts.insert(0, Doubt(c, _keys(spec, before, after), known=True))
            break
        # A blank document leaves no trace in its copies, so the person's first change gets the benefit of the doubt.
        if (doubts or not is_blank(spec, before, path)) and not is_copy_of(spec, before, outside, path):
            # It replaced every change so far.
            everything = frozenset({WILDCARD_KEY})
            doubts[:0] = [Doubt(p, everything) for q, p in sorted(changes.items()) if q <= r and protected(p, by)]
            break
        if mine:
            if lean < 0:
                unseen.insert(0, c)
            else:
                doubts.insert(0, Doubt(c, _keys(spec, before, after)))
    if unseen:
        first = unseen[0].revision
        return Origin(first - 1, tuple(unseen), tuple(d for d in doubts if d.change.revision < first))
    return Origin(latest, (), tuple(doubts))


def _keys(spec: WhiteboardSpec, before: Doc, after: Doc) -> frozenset[str]:
    """What a change was about, in the ids of the document after it (an op that inserts has no key of its own)."""
    if spec.diff is None:
        return frozenset({WILDCARD_KEY})
    there = (k for op in spec.diff(before, after) for k in spec.touches_fn(before, op))
    back = (k for op in spec.diff(after, before) for k in spec.touches_fn(after, op))
    return frozenset((*there, *back))
