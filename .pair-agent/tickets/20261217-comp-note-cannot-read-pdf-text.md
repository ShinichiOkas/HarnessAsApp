# comp-note が PDF の中身を読めていない（2026-12-17 に見つけた）

comp-pad の文字の読み取りを移植した役が、同じ試料を comp-note の `rag.py` の `extract_text` に通して見た結果（再確認はまだ）:

- PDF: 中身の文字ではなく、生のデータが返る
- Word・PowerPoint の表: セルごとにばらける
- PowerPoint の発表者ノート: 出ない

案: comp-pad の文書の読み取り（markitdown）が本物で動くと確かめられたら、SDK に移して両方で使う（R03）。comp-note の索引の中身が変わる。
