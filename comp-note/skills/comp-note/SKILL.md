---
name: comp-note
description: 共有 GUI ノート＆ローカル RAG 調査コンパニオン（comp-note）を使って、ソースフォルダの索引化・検索、出典引用つき回答、5 モード（質問・要約・レポート・編集・FAQ）による成果物 Markdown の共同作成、Dual-Lane 同期（comp_note_export sync）およびライブ待受（comp_note_listen）を行うスキル。
---

# comp-note ローカル RAG 調査・ノート共同作成スキル

ユーザーと 1 つの共有 GUI（左: ソースフォルダの木＆資料 / 中央: Markdown 成果物盤 / 右: モード切替つき会話＆履歴）を共有し、ローカル資料を根拠にした調査・要約・レポート・FAQ 作成を行うための手順と作法。

## 1. 利用可能な MCP ツール（8 本）

| ツール | 役割 |
|---|---|
| `comp_note_docs` | 文書一覧（`list`）・開く（`open`）・新規作成（`new`）・名前変更（`rename`）・履歴（`history`）・版戻し（`revert`）・取り消し／やり直し（`undo`/`redo`）・GUI 窓表示（`open_ui`） |
| `comp_note_read` | 現在の成果物盤（`blocks: [{id, text, sep}]`・`lead`・`tail`・`revision`）・直近チャット・在席状態を取得 |
| `comp_note_write` | 段落 ID（`p1`, `p2`, ...）ベースの `ops` と `base_revision` で成果物盤を外科的に更新 |
| `comp_note_reply` | 盤を変更せずに GUI の会話欄へ出典引用つき返答（Markdown）を返す |
| `comp_note_listen` | GUI 側からのユーザー発言（モード・構成・除外ファイル指定つき）や編集イベントをライブ待受する |
| `comp_note_materials` | 個別参考資料の一覧・追加・閲覧・検索・ピン留め |
| `comp_note_sources` | ソースフォルダ登録・ローカル RAG 索引・検索：`list` / `add` / `remove` / `reindex` / `files` / `read` / `open` / `search` |
| `comp_note_export` | 成果物 Markdown のファイル書き出し（`action="export", path="..."`）、および外部 `.md` からの一括盤同期（`action="sync", source_path="..."`） |

## 2. ローカル RAG 検索ワークフロー（`comp_note_sources`）

1. **フォルダ登録**: `comp_note_sources(action="add", path="<フォルダパス>")` でソースフォルダを登録（自動で索引化が走る）。
2. **状態確認・再索引**: `comp_note_sources(action="list")` で `indexed` / `total` / `status` を確認。更新時は `comp_note_sources(action="reindex", path="<フォルダパス>")`。
3. **横断検索**: `comp_note_sources(action="search", query="<検索クエリ>", top_k=8)` で関連チャンク（ファイルパス・段落番号・抜粋）を取得する。
   - GUI の左ツリーでチェックを外された除外ファイルは自動的に検索結果から除外される。発言末尾に `検索から除くファイル: ...` が付いている場合も、それらを根拠に使わないこと。
4. **原文確認**: 必要に応じて `comp_note_sources(action="read", path="<フォルダパス>", file="<相対パス>", full=True)` で全文を確認する。

## 3. 出典引用記法（必須）

調査結果・回答・成果物本文の根拠には必ず次の形式で引用を付ける（GUI が自動でクリック可能な引用バッジ・出典カードに変換し、左ペインの該当資料を強調表示する）：

```markdown
[source: <ファイルパスまたは資料ID>#<段落番号>]
```

- 例: `設計方針はデュアルレーンを採用しています [source: S:/docs/spec.md#3]。`
- 段落番号は `comp_note_sources(action="search")` の結果や対象資料の 1 始まりの段落番号を用いる。
- 検索結果に根拠が無い事項は推測で断定せず、「資料内に該当記述なし」と明記する。

## 4. 5 モードの振る舞い

GUI の会話入力欄から届く発言には `[モード: 質問|要約|レポート|編集|FAQ]` が付与される。モードに応じて以下のように振る舞う：

| モード | 振る舞い |
|---|---|
| **質問** (`qa`) | `comp_note_sources(action="search")` で根拠を引き、出典引用つきで `comp_note_reply` へ回答（盤は勝手に書き換えない） |
| **要約** (`summary`) | 対象資料の要点を構造化してまとめ、出典引用つきで回答（依頼があれば盤へ反映） |
| **レポート** (`report`) | 発言に `構成（見出し）: ...` があればその見出し構成に従い、根拠つきレポートを作成して成果物盤へ反映 |
| **編集** (`edit`) | 現在の成果物盤を `comp_note_read` で確認し、依頼箇所だけを `comp_note_write` の最小段落差分で修正 |
| **FAQ** (`faq`) | これまでの会話と資料から想定質問と回答（出典引用つき）を作成し、成果物盤へ追記する |

## 5. Dual-Lane 同期（`comp_note_export`）

- **安全差分レーン（標準）**: 既存成果物の追記・推敲・ユーザー手直し後の部分修正は `comp_note_read` → `comp_note_write`（`replace` / `insert` / `delete`）で外科的に適用する。
- **自由制作レーン**: 長文レポートの新規一括生成や大規模構成変更では、親エージェントが `.md` ファイルを直接書き出し、`comp_note_export(action="sync", source_path="<生成した.md>")` で共有 GUI 盤へ一括反映する。
- **書き出し**: `comp_note_export(action="export", path="<保存先.md>")` で成果物をファイル保存できる。

## 6. ライブ待受モード（`comp_note_listen`）

1. `comp_note_docs(action="open_ui")` で共有 GUI を開く。
2. バックグラウンドのサブエージェント等で `comp_note_listen(timeout=90)` を待機させる。
3. GUI チャットから質問・要約・レポート・編集・FAQ 依頼が届いたら即座に起床し、必要に応じて `comp_note_sources(action="search")` → `comp_note_write`（または `.md` 生成＋`comp_note_export(action="sync", ...)`）→ `comp_note_reply` で返答し、待機を継続する。
