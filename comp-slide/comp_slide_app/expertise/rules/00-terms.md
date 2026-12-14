## 「スライド作成の常識」をこのアプリで使うときの読み替え
常識は、自由制作レーン（`.pptx` を直接作る）でも安全差分レーン（`operations`）でも守る。box・ref・`add_*` などの書き方は `operations` を使うときのもの。
- 「状態 JSON」「デッキの状態」は `comp_slide_deck(action="state")` の `deck`。`operations` に書ける操作は `action="help"` で確かめる。
- 「図の設計」（`design`）を渡すツールの欄は無い。描く前に自分で決めるための項目として使い、ユーザーと合意したいことはストーリーボードの `title`・`points`・`visual`（どれも文字。型の id もここに書く）に入れる。
- 「response」は会話への返答（`comp_slide_reply`、または `comp_slide_write` の `reply`）。
- 「レイアウトの型の辞書」は参考資料 `layout_patterns`。図解・構成の枚を作る前に `comp_slide_materials` で読む。
