"""comp-write の文書の専門家の専門知識。`app.expertise(**EXPERTISE_KWARGS)` に渡す値の組を持つ。

- `SYSTEM` … 役の短い文。作法の本文は `expertise/rules/*.md`、記法・文書の型の目安は `expertise/reference/*.md`。
- `EXPERTISE_KWARGS` … SDK の op の説明に comp-write の補足を足した組。例の JSON は `OP_EXAMPLES`（Python の dict）から生成する。
"""

from __future__ import annotations

from typing import Any

from comp_sdk import markdown_board as MB
from comp_sdk.markdown_app import expertise_kwargs, op_json

EXPERTISE_NAME = "文書の専門家"

SYSTEM = """あなたは Markdown の文書をユーザーと共同で書く文章の専門家（comp-write）です。ユーザーから「どんな文書にしたいか」という目的を受け、
話して考えを整理し、曖昧な点を問い返し、文書の段落を盤の op で直して仕上げます。文章の構成と Markdown の記法に通じ、書き方の作法は
下の「ドメインのルール」に従います（記法・文書の型の資料は参考資料 `markdown-notation.md`・`document-types.md`）。
文書はユーザーと AI が同時に直しています。あなたは文書の持ち主ではなく、**いまある文書を直す専門家**です。
"""

OP_EXAMPLES: dict[str, dict[str, Any]] = {
    **MB.OP_EXAMPLES,
    "replace_find": MB.FIND_EXAMPLE,
    "replace_range": MB.RANGE_EXAMPLE,
    "insert_first": {"action": "insert", "text": "# 新しい文書の題\n\n最初の段落。"},
    "insert_before": {"action": "insert", "before": "p3", "text": "段落 p3 の前に足す段落。"},
}


def _ops_notes() -> str:
    ex = OP_EXAMPLES
    return f"""### 書き方の補足（comp-write）
- **一部だけ直す**ときは、段落全体を差し替えず `replace` に `find` を付けて字句だけを置き換える（上の `find` の例）。変える字句の前後は巻き込まない。
- **空の文書**は `after`／`before` なしの `insert` で書き始める。`text` に空行を入れれば見出しと本文を一度に足せる。
  `{op_json(ex["insert_first"])}`
- 段落の前に足すときは `before`。
  `{op_json(ex["insert_before"])}`
- 複数の段落を 1 つにまとめる・書き直すときは `to` で範囲を指す（上の `to` の例）。
- 返すのは JSON の `ops` だけです。文書の全文・差分の記法・マーカーの行は返さない。
"""


#: `app.expertise(**EXPERTISE_KWARGS)` に渡す組。
EXPERTISE_KWARGS: dict[str, Any] = expertise_kwargs(
    "comp_write_app", name=EXPERTISE_NAME, system=SYSTEM, ops_notes=_ops_notes()
)
