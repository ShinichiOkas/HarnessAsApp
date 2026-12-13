---
name: comp-write
description: 共有 GUI Markdown エディタ（comp-write）を使って、ユーザーとリアルタイムに長文ドラフトの共同執筆・段落 ID ベースの外科的差分編集・Dual-Lane 同期（.md 直接生成＋sync）・画像管理・画像埋め込み単一 .md 書き出しおよびライブ待受（comp_write_listen）を行うスキル。
---

# comp-write 共同 Markdown 執筆・推敲スキル（Dual-Lane アーキテクチャ）

ユーザーと 1 つの Markdown 文書 GUI を共有し、**段落 ID（`p1`, `p2`, ...）ベースの外科的差分編集**と**自由制作レーン（`.md` 直接生成 → `sync`）**を使い分けながら、共同執筆・推敲・画像挿入・単一ファイル書き出しを行うための手順と作法。

## 1. Dual-Lane 設計の使い分け

| レーン | 使いどころ | 手順 |
|---|---|---|
| **自由制作レーン** | 新規の長文生成・大規模な構成再編・外部スクリプトや資料からの一括生成 | 親エージェントが `.md` ファイルを直接書き出し → `comp_write_export(action="sync", source_path="...")` で共有 GUI 盤へ一括反映 |
| **安全差分レーン（標準）** | 既存文書の推敲・共同編集・ユーザーが手直しした後の部分修正 | `comp_write_read` で段落 ID（`p1`, `p2`, ...）と `revision` を確認 → `comp_write_write` で最小範囲の段落差分 op を送信 |

## 2. 利用可能な MCP ツール（8 本）

| ツール | 役割 |
|---|---|
| `comp_write_docs` | 文書一覧（`list`）・開く（`open`）・新規作成（`new`）・名前変更（`rename`）・履歴（`history`）・版戻し（`revert`）・取り消し／やり直し（`undo`/`redo`）・GUI 窓表示（`open_ui`） |
| `comp_write_read` | 現在の盤（`blocks: [{id, text, sep}]`・`lead`・`tail`・`revision`）・直近チャット・在席状態を取得 |
| `comp_write_write` | 段落 ID ベースの `ops` と `base_revision` で Markdown 盤を外科的に更新 |
| `comp_write_reply` | 盤を変更せずに GUI の会話欄へ返答（Markdown）を返す |
| `comp_write_listen` | GUI 側からのユーザー発言や編集イベントをライブ待受する |
| `comp_write_materials` | 参考資料の一覧・追加・閲覧・検索・ピン留め |
| `comp_write_images` | 添付画像の管理：`list`（一覧）・`add`（base64 追加、長辺自動リサイズ）・`get`（取得）・`delete`（削除） |
| `comp_write_export` | 画像を data URI 埋め込みした単一 `.md` ファイルの書き出し（`export`）、および外部 `.md` ファイルからの盤同期（`action="sync", source_path="..."`） |

## 3. 段落 ID ベースの外科的差分編集（`comp_write_write`）

本文全体を上書きせず、対象段落 ID（`p1`, `p2`, ...）と `base_revision` を指定して最小限の `ops` を送る：

- **単一段落の置換**:
  `{"action": "replace", "id": "p3", "text": "新しい段落テキスト"}`
- **段落内の一部語句置換（`find`）**:
  `{"action": "replace", "id": "p3", "find": "旧表現", "text": "新表現"}`
- **複数段落の範囲置換（`to`）**:
  `{"action": "replace", "id": "p2", "to": "p4", "text": "統合後の段落テキスト"}`
- **段落の挿入（`insert`）**:
  - 特定段落の後: `{"action": "insert", "after": "p2", "text": "追加する段落"}`
  - 特定段落の前: `{"action": "insert", "before": "p1", "text": "先頭に追加する段落"}`
  - 文書末尾: `{"action": "insert", "text": "末尾に追加する段落"}`
- **段落の削除（`delete`）**:
  `{"action": "delete", "id": "p5"}`（範囲削除は `to` を併用）

※ `stale`（競合）が返った場合は、最新の `comp_write_read` を取り直してユーザーの編集内容を尊重しつつ差分を再適用する。

## 4. 画像管理と埋め込み単一 `.md` 書き出し

1. **画像追加**: `comp_write_images(action="add", data="<base64>", mime_type="image/png", filename="diagram.png")` で取り込む（設定された `image_max_edge` を超える場合は自動リサイズ）。返り値の `image.url`（`/api/images/<filename>`）を本文に `![alt](/api/images/...)` として挿入する。
2. **一覧・確認・削除**: `action="list"` / `"get"` / `"delete"`（`name` 指定）。
3. **単一 `.md` 書き出し**: `comp_write_export(action="export", path="...")`（`path` 省略時は既定の `exports/<文書名>.md`）を呼ぶと、本文中の `/api/images/...` 参照がすべて data URI に展開された自己完結 `.md` が出力される。

## 5. ライブ待受モード（`comp_write_listen`）

1. `comp_write_docs(action="open_ui")` で共有 GUI を開く。
2. バックグラウンドのサブエージェント等で `comp_write_listen(timeout=90)` を待機させる。
3. GUI チャットから推敲・追記依頼が届いたら即座に起床し、`comp_write_write`（または大規模変更なら `.md` 生成＋`comp_write_export(action="sync", source_path="...")`）で反映し、`comp_write_reply` で返答して待機を継続する。
