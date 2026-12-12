"""comp-sheet の専門知識定義 —— `app.expertise(...)` に渡す値の組を持つ。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from comp_sdk._types import ExpertiseSpec

from . import board as B
from . import table_ops

EXPERTISE_NAME = "表の専門家"
EXPERTISE_DIRNAME = "expertise"
KNOWLEDGE_DIR = f"comp_sheet_app/{EXPERTISE_DIRNAME}"
EXPERTISE_DIR = Path(__file__).resolve().parent / EXPERTISE_DIRNAME
RULES_DIR = EXPERTISE_DIR / "rules"

EXPERTISE_SYSTEM = (
    "あなたは表の操作全部の専門家です。新しい表を作る・渡されたデータを流し込む・"
    "列や行を足す／消す／並べ替える・重複をまとめる・集計する・セルを直す・ほかの表と突き合わせる、も、"
    "Excel の表を 1 行ずつ処理する『処理』（盤: ブック・シート・見出しの行・絞り込み・指示・読む列・書く列・資料）を整え、"
    "行バッチ処理（comp_sheet_batch の next / submit）を実行するのも、あなたの仕事です。"
    "表そのものの作成・編集は comp_sheet_table(action='edit', ops=[...]) を使います（ブックが無ければ住み家に新しい xlsx ができます）。"
    "同じブックの別シートや別のブックの読み取りは comp_sheet_table(action='read', sheet=..., path=...) を使います。"
    "ほかの表との突き合わせは op lookup で当てます。CSV 書き出しは comp_sheet_table(action='export_csv') を使います。"
    "処理の列は見出し（headers）を見て「G列（分類）」の形で指示に書きます。"
    "行バッチ処理が開始されたら comp_sheet_batch(action='next', limit=20) で行チャンクを取得し、"
    "comp_sheet_batch(action='submit', results=...) で結果を書き戻してください。"
    "頼みを別のアシスタントへ回しません。できないことは、何ができないかと、代わりにできることを伝えます。"
)

EXPERTISE_OPS_DOC = (
    B.OPS_DOC
    + "\n\n## 表の操作（comp_sheet_table の action='edit' に渡す ops）\n"
    + table_ops.OPS_DOC
)

EXPERTISE_KWARGS: dict[str, Any] = {
    "name": EXPERTISE_NAME,
    "system": EXPERTISE_SYSTEM,
    "ops_doc": EXPERTISE_OPS_DOC,
    "knowledge_dir": KNOWLEDGE_DIR,
}


def build_expertise_spec() -> ExpertiseSpec:
    """`EXPERTISE_KWARGS` を SDK の `ExpertiseSpec` として構築する。"""
    return ExpertiseSpec(**EXPERTISE_KWARGS)
