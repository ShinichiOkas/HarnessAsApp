"""部品名（OPC の partname。`ppt/slides/slide10.xml` など）を重ねない・重なりを見つける（B19）。

**なぜ要るか**: python-pptx の `Slides.add_slide` は新しいスライドの部品名を「スライド数 + 1」で決める
（`PresentationPart._next_slide_partname`）。スライドを消した後に足すと、まだ残っている別のスライドと同じ名前になり
（10 枚から 1 枚消して 1 枚足すと `slide10.xml` が 2 つ）、保存した zip に同じ名前が 2 回書かれる
（`UserWarning: Duplicate name`）。開けて枚数も合うので保存前の検査は通り、PowerPoint で開いたときの
修復ダイアログ・内容の欠落につながる。ノート・画像・グラフ・SVG は `package.next_partname`（存在する名前を避ける）を
使うので重ならない（B19 の洗い出し）。

- `ensure_unique_partname(part)` ＝ 追加した part の名前が既存と重なっていたら空いている名前へ付け替える（`add_slide` の直後）
- `heal_collisions(prs)` ＝ 既に重なっている名前（人間が開いた後に残った孤児のスライドなど）を保存前に付け替える
- `zip_duplicate_names(blob)` ＝ 書き出した zip の中の重複（大文字小文字を区別しない。OPC の部品名は ASCII 大文字小文字を区別しない）
"""
from __future__ import annotations

import io
import logging
import re
import zipfile
from collections import defaultdict

from pptx.opc.packuri import PackURI

logger = logging.getLogger("comp_slide_app.deck.partnames")

_NUMBERED = re.compile(r"^(?P<stem>.*?)(?P<num>\d+)(?P<ext>\.[^./]*)?$")


def _key(part) -> str:
    return str(part.partname).lower()


def zip_duplicate_names(blob: bytes) -> list[str]:
    """zip の中で 2 回以上現れる名前（小文字に揃えて数える。昇順）。zip として読めなければ `zipfile.BadZipFile`。"""
    seen: dict[str, int] = defaultdict(int)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for name in z.namelist():
            seen[name.lower()] += 1
    return sorted(k for k, n in seen.items() if n > 1)


def free_partname(package, like: str) -> PackURI:
    """`like`（例 `/ppt/slides/slide10.xml`）と同じ形で、パッケージのどの part とも重ならない部品名。"""
    used = {_key(p) for p in package.iter_parts()}
    m = _NUMBERED.match(like)
    if m:
        stem, ext = m.group("stem"), m.group("ext") or ""
    else:
        dot = like.rfind(".")
        stem, ext = (like[:dot], like[dot:]) if dot > like.rfind("/") else (like, "")
    n = 1
    while f"{stem}{n}{ext}".lower() in used:
        n += 1
    return PackURI(f"{stem}{n}{ext}")


def ensure_unique_partname(part) -> str | None:
    """`part`（今追加したもの）の名前が別の part と重なっていたら空いている名前へ付け替える。付け替えたら新しい名前を返す。"""
    package = part.package
    mine = _key(part)
    if not any(p is not part and _key(p) == mine for p in package.iter_parts()):
        return None
    old = str(part.partname)
    new = free_partname(package, old)
    part.partname = new
    logger.info("part name %s was already used; the new part was named %s", old, new)
    return str(new)


def heal_collisions(prs) -> list[tuple[str, str]]:
    """パッケージの中で名前が重なっている part を付け替える（`(旧, 新)` の一覧）。

    重なったときは、スライド一覧（`sldIdLst`）に載っているスライドを残し、そうでないもの（スライドを消したときに
    別のスライドのハイパーリンクが指していて残った孤児など）を付け替える。どちらも載っている／載っていないなら
    先に見つかったほうを残す。縮退経路なので警告ログを残す。
    """
    package = prs.part.package
    live = {id(s.part) for s in prs.slides}
    groups: dict[str, list] = defaultdict(list)
    for part in package.iter_parts():
        groups[_key(part)].append(part)
    renamed: list[tuple[str, str]] = []
    for parts in groups.values():
        if len(parts) < 2:
            continue
        parts.sort(key=lambda p: 0 if id(p) in live else 1)   # 安定ソート: 載っているスライドが先頭＝残る
        for p in parts[1:]:
            old = str(p.partname)
            new = free_partname(package, old)
            p.partname = new
            renamed.append((old, str(new)))
            logger.warning("duplicate part name %s found before saving; renamed one of them to %s", old, new)
    return renamed
