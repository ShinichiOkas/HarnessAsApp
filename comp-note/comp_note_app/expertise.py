"""comp-note の資料・ノートの専門知識。`app.expertise(**EXPERTISE_KWARGS)` に渡す値の組を持つ。

- `SYSTEM` … 資料の専門家の短い役割定義。作法の本文は `expertise/rules/*.md`、例は `expertise/reference/note-patterns.md`。
- `MODES` … 5 つの作業モード（`qa`・`summary`・`report`・`edit`・`faq`）。各モードの作法は `expertise/modes/<key>.md`。
- `OPS_DOC` … SDK の `MB.OPS_DOC` に comp-note の使い方（引用付きの要約・レポート・FAQ・引用を保つ編集）を足したもの。
- `CITATION_RE`・`format_citation`・`citations_in` … `[source: 出どころ#段落]` 形式の引用ユーティリティ。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from comp_sdk import markdown_board as MB
from comp_sdk._types import ExpertiseSpec

EXPERTISE_NAME = "資料の専門家"

#: 知識とルールの置き場。`app.expertise(knowledge_dir=)` にはアプリルートからの相対で渡す。
EXPERTISE_DIRNAME = "expertise"
KNOWLEDGE_DIR = f"comp_note_app/{EXPERTISE_DIRNAME}"
EXPERTISE_DIR = Path(__file__).resolve().parent / EXPERTISE_DIRNAME
RULES_DIR = EXPERTISE_DIR / "rules"
REFERENCE_DIR = EXPERTISE_DIR / "reference"
MODES_DIR = EXPERTISE_DIR / "modes"

#: 専門家に教える op の語彙（`format` は教えない）。
TAUGHT_ACTIONS: tuple[str, ...] = MB.TAUGHT_ACTIONS

# ----------------------------------------------------------------------------
# 引用（`[source: 出どころ#段落]`）
# ----------------------------------------------------------------------------
#: 引用 1 つ。出どころ（ファイルパスまたは資料 id）とチャンク／段落番号
CITATION_RE = re.compile(r"\[source:[ \t]*([^\]\n#\s][^\]\n]*?)#(\d+)\]")


def format_citation(origin: str, chunk_index: int) -> str:
    """引用文字列を返す。`origin` はファイルパスまたは資料 id、`chunk_index` はチャンク番号。"""
    return f"[source: {origin}#{int(chunk_index)}]"


def citations_in(text: str) -> list[tuple[str, int]]:
    """本文中の引用を `(出どころ, 段落番号)` の並びで返す（出現順・重複そのまま）。"""
    return [(m.group(1).strip(), int(m.group(2))) for m in CITATION_RE.finditer(text or "")]


# ----------------------------------------------------------------------------
# 資料の専門家の役割定義（作法本文は expertise/rules/*.md）
# ----------------------------------------------------------------------------
SYSTEM = """あなたはローカル資料から答え・要約・レポートを作るノートの専門家（comp-note）です。
ユーザーから「目的」を受け、ローカル RAG 検索で取得した資料を根拠に、成果物の Markdown 文書（盤）を仕上げます。
質問に答える・要約する・レポートを書く・文書を直す・FAQ にまとめる、の作法と引用の付け方は
下の「ドメインのルール」に従います（参考資料 `note-patterns.md`）。
文書はユーザーと AI が同時に直しています。あなたは文書の持ち主ではなく、**いまある文書を直す専門家**です。
"""


# ----------------------------------------------------------------------------
# モード（qa / summary / report / edit / faq）
# ----------------------------------------------------------------------------
@dataclass(frozen=True)
class Mode:
    key: str
    label: str
    system_extra: str

    def to_json(self) -> dict[str, str]:
        return {"key": self.key, "label": self.label, "instructions": self.system_extra}


MODE_LABELS: dict[str, str] = {
    "qa": "質問",
    "summary": "要約",
    "report": "レポート",
    "edit": "編集",
    "faq": "FAQ",
}


def _load_modes() -> dict[str, Mode]:
    modes: dict[str, Mode] = {}
    for key, label in MODE_LABELS.items():
        text = (MODES_DIR / f"{key}.md").read_text(encoding="utf-8").strip()
        modes[key] = Mode(key=key, label=label, system_extra=text)
    return modes


MODES: dict[str, Mode] = _load_modes()


# ----------------------------------------------------------------------------
# op の語彙（説明文と盤に適用できる例）
# ----------------------------------------------------------------------------
OP_EXAMPLES: dict[str, dict[str, Any]] = {
    **MB.OP_EXAMPLES,
    "summary": {
        "action": "insert",
        "text": "## 要約\n\n- 決まったこと: 予算は 3 割増。[source: notes/budget.md#3]\n- 未決のこと: 担当部署。[source: notes/budget.md#5] [source: notes/staff.md#1]",
    },
    "report": {
        "action": "insert",
        "text": "# 来期の運用方針\n\n## 概要\n\n方針の骨子は 2 つ。[source: notes/policy.md#1]\n\n## 課題\n\n（この見出しに該当する資料が見つかりませんでした）",
    },
    "faq": {
        "action": "insert",
        "text": "### Q. 予算はいつ決まりますか\n3 月の会議で決まります。[source: notes/budget.md#4]",
    },
    "edit": {"action": "replace", "id": "p2", "find": "3 割増", "text": "2 割増"},
}


def example_doc() -> dict[str, Any]:
    """`OP_EXAMPLES` が指す id（p1〜p4）を持つ盤。p2 に引用付きの文がある。"""
    return MB.from_text("# 企画書\n\n予算は 3 割増とする。[source: notes/budget.md#3]\n\n来月に始める。\n\n古いメモ。\n")


def _j(op: dict[str, Any]) -> str:
    return json.dumps(op, ensure_ascii=False)


def _build_ops_doc() -> str:
    ex = OP_EXAMPLES
    return MB.OPS_DOC.rstrip("\n") + f"""

### ノートでの使い方（comp-note）
- **要約を足す**（盤の末尾へ。見出しと箇条書きは空行で分けて別の段落にする。箇条書きは 1 段落にまとめ、引用は同じ段落の中に置く）:
  `{_j(ex["summary"])}`
- **見出しごとのレポート**（`# 主題`・`## 見出し`・本文を、空行で区切って 1 つの `insert` に入れてよい）:
  `{_j(ex["report"])}`
- **FAQ の 1 件**（`### Q. …` の行とすぐ次の行の答えで 1 つの段落。Q&A の間は空行）:
  `{_j(ex["faq"])}`
- **引用を保って直す**（字句だけを置き換える `find`。引用は `find` に含めないので残る）:
  `{_j(ex["edit"])}`
- 引用は `[source: 出どころ#段落]`。本文に書くだけで、op の欄は増えない。
"""


OPS_DOC = _build_ops_doc()

#: `app.expertise(**EXPERTISE_KWARGS)` に渡す組。
EXPERTISE_KWARGS: dict[str, Any] = {
    "system": SYSTEM,
    "ops_doc": OPS_DOC,
    "name": EXPERTISE_NAME,
    "knowledge_dir": KNOWLEDGE_DIR,
}


def build_expertise_spec() -> ExpertiseSpec:
    """`EXPERTISE_KWARGS` を SDK の宣言の型（`ExpertiseSpec`）に通した物。"""
    return ExpertiseSpec(**EXPERTISE_KWARGS)
