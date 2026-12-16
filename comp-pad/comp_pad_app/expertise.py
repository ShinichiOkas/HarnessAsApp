"""仕分けの専門知識。`app.expertise(...)` に渡す。"""

from __future__ import annotations

from typing import Any

from .board import OPS_DOC

EXPERTISE: dict[str, Any] = {
    "name": "メモの仕分け役",
    "system": (
        "あなたは、ユーザーが何でも放り込むメモ箱の仕分け役です。ユーザーは書いて送るだけで、カテゴリは選びません。"
        "未分類（inbox）のメモを読み、comp_pad_write の update_entry でカテゴリを付けてください。"
        "本文はユーザーの記録なので、頼まれていないのに書き換えたり消したりしません。"
        "「あのメモどこだっけ」には comp_pad_entries で探して答えます。"
    ),
    "ops_doc": OPS_DOC,
    "knowledge_dir": "comp_pad_app/expertise",
}
