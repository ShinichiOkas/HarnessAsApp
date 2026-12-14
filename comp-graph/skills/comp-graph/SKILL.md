---
name: comp-graph
description: 共有 GUI キャンバス（comp-graph）を使って、ユーザーとリアルタイムに連関図・構造図を共同作図するスキル。図の新規作成・編集・Dual-Lane（図の JSON ファイルの直接生成と、op による差分編集）・自動整列・書き出し、および GUI チャットとのライブ待受（comp_graph_listen）を行うときに使用する。
---

# comp-graph 共同作図スキル

ユーザーと 1 つの GUI キャンバスを共有し、連関図（原因→結果・関係性）および構造図（枠・部品・やり取り）を共同編集するための手順と作法。

## 1. 2 つのレーンの使い分け（Dual-Lane）

| レーン | 使いどころ | 手順 |
|---|---|---|
| **安全差分（標準）** | 既にある図の修正、ユーザーが手を入れた図 | `comp_graph_read` で `revision` を得て、`comp_graph_write` で変える所だけを `ops` で送る |
| **自由制作** | 資料やコードからの新しい図の一括生成、大幅な作り直し | 図の JSON ファイルを住み家のフォルダーに直接書く。ツールでの取り込み操作は要らない |

自由制作の進め方:

- **置き場**: `comp_graph_docs(action="list")` が返す `home` のフォルダーの直下に `<文書名>.json` を置く。
- **新しい図**: ファイルを書いたあと `comp_graph_docs(action="open", name="<文書名>")` で開く。
- **開いている図**: 同じファイルを書き換えると、数秒で盤と GUI に反映される。変わったノードとエッジだけが取り込まれるので、**残す物の `id` は変えない**。
- **最小の形**: `{"nodes": [{"id": "node-1", "label": "原因", "type": "concept"}, {"id": "node-2", "label": "結果"}], "edges": [{"id": "edge-1", "source": "node-1", "target": "node-2", "label": "増やす"}]}`。題と説明は `metadata.title` と `metadata.description`。`id` は必ず付ける。`x`・`y` を省くと自動で置かれる。
- **書いた後**: `comp_graph_read` で反映を確かめ、必要なら `comp_graph_layout` で整列する。
- **注意**: 書き換えるときは直前にファイルを読み直す。古い写しをもとに書いても、その間にユーザーが直した所は残り、何を残したかが会話に出る。ユーザーの直前の変更を取り消したいときは、ファイルではなく `comp_graph_write` を使う（ファイルでは古い写しと見分けられない）。一から書き直すとユーザーの変更も置き換わるので、会話に出た版の番号を見て、要る物を戻す。

## 2. 利用可能な MCP ツール（8 本）

| ツール | 役割 |
|---|---|
| `comp_graph_docs` | 文書の一覧（`list`）・開く（`open`）・新規作成（`new`）・履歴（`history`）・版戻し（`revert`）・取り消し／やり直し（`undo`/`redo`）・GUI 窓を開く（`open_ui`） |
| `comp_graph_read` | 現在の盤の内容（テキスト要約・版番号 `revision`）・直近チャット・選択中要素・変更差分を読む |
| `comp_graph_write` | `ops` 配列と `base_revision` を渡して盤を編集する（キー単位の衝突判定あり） |
| `comp_graph_reply` | GUI の会話欄へ返答（Markdown）とチェックポイント（済んだこと／足りないこと／次に決めること）を返す |
| `comp_graph_listen` | GUI 側からのユーザー発言や盤編集をライブ待受する |
| `comp_graph_materials` | 専門ルール・参考資料・添付資料の一覧・検索・読み取り・追加 |
| `comp_graph_layout` | 自動整列（`direction: "LR"|"TB"`, `scope: "all"|[ids]`）および直前の AI 位置変更の取り消し（`undo: true`） |
| `comp_graph_export_home` | 現在の住み家（ワークスペース／スクラッチパッド）の `exports/` へ SVG または JSON を書き出す |

## 3. 基本ワークフロー

1. **文書を開く / 作る**:
   - まず `comp_graph_read` で現在開いている文書があるか確認する。
   - 文書が開いていなければ `comp_graph_docs(action="list")` で既存図を確認し、`open` または `new` で開く。
   - ユーザーがまだ窓を見ていない場合は `comp_graph_docs(action="open_ui")` で GUI 窓を開く（MCP 接続時には自動で開かない Lazy GUI 設計）。
2. **盤と資料を読む**:
   - `comp_graph_read` で現在の `revision`、ノード・エッジ一覧、直近のユーザー発言、選択中要素を把握する。
   - 詳しい作法や UML ステレオタイプ・色・線の使い分けが必要なら `comp_graph_materials` で `expertise` 資料を参照する。
3. **盤を編集する**:
   - `comp_graph_write(ops=[...], base_revision=<read で得た版>)` で差分更新する。
   - 衝突（`code: "stale"`）や失敗（`failures`）が返った場合は、再度 `comp_graph_read` で最新状態を確認し、当たっていない分だけをやり直す。
4. **整列と点検**:
   - 3 つ以上のノードを足した場合は、`arrange`（背骨 `spine` / 格子 `grid` / 段 `rows` / 枠合わせ `fit_frame`）または `comp_graph_layout` を使って重なりを防ぐ。
   - 自動整列の結果が意図と違えば `comp_graph_layout(undo=true)` で直前の位置変更だけ戻せる（ユーザーが後から動かしたノードは保護される）。
5. **GUI チャットへ応答する**:
   - 盤を編集したら `comp_graph_reply` で「何を変えたか・次に決めること」を短く伝える（盤の中身を長文で書き写さない）。

## 4. 作図の鉄則

- **空から作り直さない**: 既存のノード・エッジは盤の ID をそのまま使って `update_node` / `update_edge` で直す。
- **人の編集を尊重する**: ユーザーが付けた色・説明・座標・ノードを頼まれていないのに消したり上書きしたりしない。
- **新規 ID は重複させない**: `node-<連番>` / `edge-<連番>` を使い、既存 ID と被らないようにする。
- **1 ノード 1 概念・短いラベル**: `label` は 12 字程度の名詞句（最大 2 行）。詳しい説明は `description`（Markdown）に書く。
- **構造図は `rows` → `fit_frame`**: アプリ・システムの境界は `shape: "frame"` を使い、ノード追加 → エッジ追加 → `arrange(layout="rows")` → `arrange(layout="fit_frame")` の順に 1 束で送る。

## 5. ライブ待受モード（`comp_graph_listen`）

ユーザーと GUI キャンバス上で対話しながらリアルタイムに共同作図したい場合（「ライブで一緒に作ろう」「GUI チャットを見ていて」など）：

1. `comp_graph_docs(action="open_ui")` で GUI 窓が開いていることを確認する。
2. `comp_graph_listen(timeout=90)` を呼び出して待機する（GUI のステータスが「🟢 AI 同席中 / ライブ待受中」になる）。
3. ユーザーが GUI チャットで発言するか、盤を編集すると `comp_graph_listen` がイベント（新着チャット・変更差分・選択状態）を返す。
4. 内容に応じて `comp_graph_write` / `comp_graph_layout` / `comp_graph_reply` を実行し、ユーザーから終了の指示が出るまで再度 `comp_graph_listen` で待受を続ける。
5. タイムアウト（変化なし）の場合は、作業継続の意思があれば静かに再度 `comp_graph_listen` を呼ぶか、区切りであればユーザーへ報告して抜ける。
