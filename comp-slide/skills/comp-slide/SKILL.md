---
name: comp-slide
description: 共有 GUI スライドエディタ（comp-slide）を使って、ユーザーとリアルタイムにストーリーボード合意・自由制作レーンによる高品質 PowerPoint(PPTX)生成と sync 反映・安全差分レーンによる精密編集・PNG プレビュー視覚確認・品質検査およびライブ待受（comp_slide_listen）を行うスキル。
---

# comp-slide 共同スライド作成・編集スキル（Dual-Lane アーキテクチャ）

ユーザーと 1 つのスライド GUI を共有し、**親エージェント（Antigravity / Claude Code）の自由な制作能力を縛らずに最大限活かしつつ**、GUI 共有・ストーリーボード合意・PowerPoint COM/Pillow プレビュー・品質検査・安全差分編集を統合して行うための手順と作法。

## 1. Dual-Lane 設計の基本原則

`comp-slide` は「PPTX 生成の唯一の門番」ではなく、**共有ステージ（合意・視覚確認・品質検査・安全差分編集の場）**として機能する。目的に応じて 2 つのレーンを使い分ける：

| レーン | 使いどころ | 手順 |
|---|---|---|
| **自由制作レーン（推奨）** | 新規スライド作成・大幅リデザイン・図解やカスタムレイアウト重視の制作 | 親エージェントが制約ゼロで `.pptx` を直接生成（素の `python-pptx`、図版・グラフ・画像生成等を自在に活用） → `comp_slide_deck(action="sync")`（または `source_path` 指定）で共有 GUI 反映＋PNG レンダリング＋品質検査を一括実行 |
| **安全差分レーン** | 既存 PPTX の部分修正・客先テンプレート改修・ユーザーが PowerPoint で手直しした後の微調整 | `comp_slide_deck(action="operations")` で保護要素（チャート・SmartArt・アニメーション等）を守りながらアトミックに差分適用 |

- **ストーリーボード（`comp_slide_write` の `sb_*`）** は「構成・要点・台本をユーザーと合意するための共有ホワイトボード」として使う。
- PPTX を丸ごと入れ替える操作（`sync` の `source_path`・`import_pptx`・`build_from_storyboard`）は、前の版の写しの場所を `previous_pptx` で返す（新しい順に 5 つ残る）。ユーザーが PowerPoint で直した後なら、入れ替える前に直した所を取り込むか、入れ替えてよいか相談する。
- `build_from_storyboard` の `kept_human_cards` は、生成の間にユーザーが直したので触らなかったカード。
- `comp_slide_deck(action="build_from_storyboard")` は超速ラフ下書き専用の任意オプション（高品質な本番スライドでは自由制作レーンを使う）。

## 2. 利用可能な MCP ツール（8 本）

| ツール | 役割 |
|---|---|
| `comp_slide_docs` | 文書一覧（`list`）・開く（`open`）・新規作成（`new`）・履歴（`history`）・版戻し（`revert`）・取り消し／やり直し（`undo`/`redo`）・GUI 窓表示（`open_ui`） |
| `comp_slide_read` | 現在の盤（タイトル・目的・対象読者・スタイル・`pptx_path`・ストーリーボード・PPTX スライド要約）・直近チャット・選択状態を取得 |
| `comp_slide_write` | `ops`（`set` / `sb_set` / `sb_add` / `sb_update` / `sb_delete` / `sb_move` / `sb_replace`）と `base_revision` でストーリーボードやメタ情報を更新 |
| `comp_slide_reply` | 盤を変更せずに GUI の会話欄へ返答（Markdown）を返す |
| `comp_slide_listen` | GUI 側からのユーザー発言や「💬 このスライドを AI に相談」イベントをライブ待受する |
| `comp_slide_materials` | 参考資料の一覧・追加・閲覧・検索・ピン留め |
| `comp_slide_deck` | PPTX の状態確認（`state`）・**自由制作レーン同期＆再描画＆品質検査（`sync`）**・安全差分操作（`operations`）・任意ラフ生成（`build_from_storyboard`）・取込（`import_pptx`）・書出（`export_pptx`）・操作ヘルプ（`help`） |
| `comp_slide_preview` | PNG プレビュー生成（`render`）・品質検査（`inspect`）・台本取得／更新（`script`）・読み辞書管理（`glossary`）・声設定／一覧（`voices`）・差分音声合成（`tts`）・MP4 動画生成（`video`）・メディア一括検証（`verify`） |

## 3. 推奨ワークフロー

### A. 新規作成・大幅リデザイン（自由制作レーン → `sync`）
1. `comp_slide_docs(action="new", name="...")`（または `open`）と `open_ui` で共有 GUI を開く。
2. 必要に応じ `comp_slide_write` でストーリーボード（構成・要点・台本）をユーザーと合意する。
3. `comp_slide_read` または `comp_slide_deck(action="state")` で作業用 `pptx_path` を確認する。
4. 親エージェントの通常ツールで、スライドごとに最適なレイアウト・タイポグラフィ・図版を自由設計して `.pptx` を直接生成（`pptx_path` へ直接保存、または別パスに保存）する。
5. `comp_slide_deck(action="sync")`（別パスなら `source_path="..."` を指定）を呼ぶ：
   - PowerPoint COM（または Pillow）で 1280×720 PNG を生成し、共有 GUI を即座にライブ更新する。
   - 品質検査（`quality`）と全スライドのローカル PNG パス（`images[].path`）が返る。
   - ※ `pptx_path` を直接上書きした場合、バックグラウンドファイル監視（2 秒間隔）でも自動反映される。
6. 返された `images[].path` を画像として読み込み、視覚的にレイアウト崩れ・孤立改行・余白を確認して磨き上げる。

### B. 既存 PPTX・人間手直し後の微修正（安全差分レーン）
1. `comp_slide_deck(action="import_pptx", source_path="...")` で既存 `.pptx` を取り込む（既存作業中なら不要）。
2. `comp_slide_deck(action="state")` で `slide_id`・`shape_id`・座標を確認し、`comp_slide_deck(action="operations")` で部分編集する（保護要素を壊さず、自動で PNG 再描画＆GUI 更新される）。
3. 完成品の書き出しは `comp_slide_deck(action="export_pptx", output_path="...")` を実行する。

## 4. 台本・読み辞書・音声合成（TTS）・動画作成（MP4）・検証

すべてのメディア機能は既存の `comp_slide_preview` ツール（8 本枠維持）と共有 GUI の「🎙 台本・音声」「📖 読み辞書」タブから利用できる。

### 台本管理（`action="script"`）
- 参照: `comp_slide_preview(action="script")` — 全スライドのスピーカーノート・マークアップ問題・読み辞書適用後テキスト・音声キャッシュ状態・合計推定尺を取得する。
- 更新: `comp_slide_preview(action="script", sub_action="set", slide_no=1, text="...")` — 指定スライドの台本（スピーカーノート）を PPTX へ書き込み、最新レポートを返す。
- **マークアップ記法**: 間（ポーズ）・読み指定などの記法は `script` 応答の `syntax_summary` を参照し、構文警告（`issues`）が出ない状態で保存する。

### 読み辞書（`action="glossary"`）
- 一覧: `comp_slide_preview(action="glossary", sub_action="list")`
- 追加: `comp_slide_preview(action="glossary", sub_action="add", term="HarnessAsApp", reading="ハーネスアズアップ", note="製品名")`
- 更新: `comp_slide_preview(action="glossary", sub_action="update", term="...", reading="...", note="...")`
- 削除: `comp_slide_preview(action="glossary", sub_action="delete", term="...")`

### 声設定と音声合成（`action="voices"` / `action="tts"`）
- 声一覧・設定確認: `comp_slide_preview(action="voices", locale="ja")`
- 声設定変更: `comp_slide_preview(action="voices", voice="ja-JP-NanamiNeural", rate=0, pitch=0)`
- 差分音声合成: `comp_slide_preview(action="tts", voice="ja-JP-NanamiNeural", rate=0, pitch=0, force=False)`
  - 変更のあったスライドだけを差分合成し、共有 GUI で試聴可能な `audio_url` を返す（全再合成する場合は `force=True`、特定スライドのみは `slide_numbers=[1, 2]`）。

### 動画作成（`action="video"`）とメディア検証（`action="verify"`）
- MP4 動画生成: `comp_slide_preview(action="video", height=720, output_path="")` — プレビュー画像と音声を結合して MP4 を生成し、GUI 再生用 `video_url` と保存パスを返す。
- メディア検証: `comp_slide_preview(action="verify")` — 全スライドの台本・音声キャッシュ・動画の整合性や欠落を一括検査する。

## 5. ライブ待受モード（`comp_slide_listen`）

1. `comp_slide_docs(action="open_ui")` で GUI 窓を開く。
2. バックグラウンドのサブエージェント等で `comp_slide_listen(timeout=90)` を待機させる。
3. GUI チャットや「💬 このスライドを AI に相談」ボタンから依頼が届いたら即座に起床し、自由制作レーン＋`sync` または安全差分レーン `operations` で反映し、`comp_slide_reply` で返答して待機を継続する。
