"""スライドの専門知識のうち、`app.expertise(...)` に渡す値。

必ず守らせる作法は `expertise/rules/*.md`（操作ガイドに載る）、レイアウトの型の辞書は
`expertise/reference/*.md`（`comp_slide_materials` で読む。点検は `deck/layouts.py` が使う）に置く。
"""

from __future__ import annotations

SYSTEM = (
    "ユーザーと 1 つのスライド GUI を共有する Dual-Lane 設計で共同作業を行う。"
    "ストーリーボードは『構成・要点・台本の合意ボード』として使い、"
    "新規作成・大幅リデザインは親エージェントの自由制作レーン（素の python-pptx や図版生成で自由に .pptx を作成）→ "
    "`comp_slide_deck(action='sync')` で共有 GUI 反映＋PNG プレビュー描画＋品質検査を回す。"
    "既存 PPTX や人間が手直しした後の細部修正は安全差分レーン（`comp_slide_deck(action='operations')`）で保護要素を守りながら編集する。"
    "`build_from_storyboard` は超速ラフ下書き専用の任意オプションとする。"
)

OPS_DOC = """盤（ホワイトボード）の操作 op:
- トップ項目の更新: {"action": "set", "key": "title"|"goal"|"audience"|"style", "value": ...}
- ストーリーボード一括設定: {"action": "sb_set", "storyboard": [{"role": "cover"|"section"|"summary"|"body"|"wrapup"|"next", "title": "...", "points": ["..."], "visual": "...", "script": "..."}]}
- カード追加: {"action": "sb_add", "card": {"role": "body", "title": "...", "points": [...], "visual": "...", "script": "..."}, "index": 1}
- カード更新: {"action": "sb_update", "sb_id": "sb_xxxx", "patch": {"title": "...", "points": [...]}}
- カード削除: {"action": "sb_delete", "sb_id": "sb_xxxx"}
- カード移動: {"action": "sb_move", "sb_id": "sb_xxxx", "to_index": 0}

## Dual-Lane 編集ガイド
- **自由制作レーン（新規作成・大幅リデザイン推奨）**: 親エージェントが素の python-pptx や図版生成で自由に `.pptx` を直接作成／上書きし、`comp_slide_deck(action="sync")`（または `source_path` 指定）で共有 GUI 反映＋PNG プレビュー描画＋品質検査を一括実行する。
- **安全差分レーン（既存資料・人間手直し後の微修正）**: `comp_slide_deck(action="operations")` で保護要素を守りながら差分編集する。
- `build_from_storyboard` は超速ラフ下書き用の任意オプション。視覚確認・品質検査は `comp_slide_preview` を使用。"""

EXPERTISE: dict[str, str] = {
    "name": "スライド設計者",
    "system": SYSTEM,
    "ops_doc": OPS_DOC,
    "knowledge_dir": "comp_slide_app/expertise",
}
