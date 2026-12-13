---
name: comp-slide
description: 共有 GUI スライドエディタ（comp-slide）を使って、ユーザーとリアルタイムにストーリーボード設計・PowerPoint(PPTX)一括生成・精密編集・PNG プレビュー確認・品質検査および GUI チャットのライブ待受（comp_slide_listen）を行うスキル。
---

# comp-slide 共同スライド作成・編集スキル

ユーザーと 1 つのスライド GUI を共有し、ストーリーボードの構成設計から PowerPoint（`.pptx`）の一括生成・精密な図形／テキスト／表／グラフ編集・PNG プレビューによる視覚確認・品質検査までを一貫して行うための手順と作法。

## 1. 利用可能な MCP ツール（8 本）

| ツール | 役割 |
|---|---|
| `comp_slide_docs` | スライド文書の一覧（`list`）・開く（`open`）・新規作成（`new`）・履歴（`history`）・版戻し（`revert`）・取り消し／やり直し（`undo`/`redo`）・GUI 窓表示（`open_ui`） |
| `comp_slide_read` | 現在の盤（タイトル・目的・対象読者・スタイル・ストーリーボード・PPTX スライド要約）・直近チャット・選択スライド／カードを取得 |
| `comp_slide_write` | `ops`（`set` / `sb_set` / `sb_add` / `sb_update` / `sb_delete` / `sb_move` / `sb_replace`）と `base_revision` を渡してストーリーボードやメタ情報を更新 |
| `comp_slide_reply` | 盤を変更せずに GUI の会話欄へ返答（Markdown）とチェックポイントを返す |
| `comp_slide_listen` | GUI 側からのユーザー発言や「このスライドを AI に相談」イベントをライブ待受する |
| `comp_slide_materials` | 参考資料の一覧・追加・閲覧・検索・ピン留め |
| `comp_slide_deck` | PPTX 実体の状態確認（`state`）・操作配列の適用（`operations`）・ストーリーボードからの一括生成（`build_from_storyboard`）・既存 `.pptx` の取込（`import_pptx`）・書き出し（`export_pptx`）・対応操作ヘルプ（`help`） |
| `comp_slide_preview` | PPTX スライドの PNG プレビュー生成（`render`）とレイアウト／コントラスト／文字サイズ等の品質検査（`inspect`） |

## 2. 基本ワークフロー

### A. ストーリーボード設計 → PPTX 一括生成
1. `comp_slide_read` で現在の文書・ストーリーボード・PPTX の状態を確認する。文書が開いていなければ `comp_slide_docs(action="new", name="...")` または `open` で開く。
2. 必要に応じて `comp_slide_materials` で参考資料を読み込む。
3. `comp_slide_write` でタイトル・目的・対象読者・スタイルとストーリーボードを設計する：
   - カードの `role` は `cover`（表紙）／`section`（章扉）／`summary`（要約）／`body`（本論）／`wrapup`（まとめ）／`next`（次のアクション）から選ぶ。
   - 各カードに `title`・`points`（箇条書き配列）・`visual`（図表やレイアウト案）・`script`（スピーカーノート）を持たせる。
4. `comp_slide_deck(action="build_from_storyboard", replace=True, theme="clean")` を呼び、ストーリーボードから 16:9 PPTX を一括生成する。
   - 生成と同時にプレビュー PNG が自動描画され、GUI へ即座に反映される。

### B. `comp_slide_deck(action="operations")` による精密編集
1. まず `comp_slide_deck(action="state")` で現在の `slide_id`・`shape_id`・レイアウト一覧・既存図形の座標を取得する。操作仕様を確認したいときは `comp_slide_deck(action="help")` を呼ぶ。
2. `operations` 配列を組み立て、必要に応じ `dry_run=True` で事前検証してから `dry_run=False` で適用する：
   - スライド追加／削除／移動: `add_slide`, `delete_slide`, `move_slide`
   - テキスト・図形・表・画像・背景・ノート: `add_textbox`, `set_text`, `replace_text`, `add_shape`, `format_shape`, `add_table`, `set_cell`, `format_cells`, `add_image`, `set_background`, `set_notes`
   - 配置・整列: `move_shape`, `align_shapes`, `distribute_shapes`, `reorder_shape`, `group_shapes`
   - 座標 `box` はスライド幅・高さに対する百分率（`{"x": 0..100, "y": 0..100, "w": ..., "h": ...}`）、塗り `fill` は `{"color": "#RRGGBB"}` または `"none"` で指定する。
3. 適用すると自動で PNG プレビューが再生成され、GUI が更新される。

### C. プレビュー確認と品質検査（`comp_slide_preview`）
1. `comp_slide_preview(action="render")` で最新 PNG を取得し、返却されたローカル PNG パスを画像として読み込んで視覚的に崩れ・重なり・余白バランスを確認する。
2. `comp_slide_preview(action="inspect")` を実行し、文字サイズ下限・コントラスト比・図形のはみ出し等の品質チェック結果を確認し、問題があれば `comp_slide_deck(action="operations")` で修正する。
3. 完成した `.pptx` を任意の場所へ納品するときは `comp_slide_deck(action="export_pptx", output_path="...")` を実行し、書き出し先パスをユーザーへ報告する。

### D. 既存 PPTX の取り込みと改修
1. `comp_slide_deck(action="import_pptx", source_path="...")` で既存 `.pptx` を取り込む（自動で全スライドの PNG プレビューが生成される）。
2. `comp_slide_deck(action="state")` と `comp_slide_preview(action="inspect")` で現状を把握し、`operations` で差分編集する。

## 3. ライブ待受モード（`comp_slide_listen`）

ユーザーと GUI 上でリアルタイムにスライドを共同編集したい場合：

1. `comp_slide_docs(action="open_ui")` で GUI 窓を開く。
2. `comp_slide_listen(timeout=90)` で待機する。
3. GUI チャットからの発言や、ユーザーが「💬 このスライドを AI に相談」ボタンから送った依頼が届いたら即座に起床する。
4. 依頼内容に応じて `comp_slide_write` / `comp_slide_deck` / `comp_slide_preview` を実行し、`comp_slide_reply` で結果と次の提案を報告してから、再度 `comp_slide_listen` で待機を続ける。
