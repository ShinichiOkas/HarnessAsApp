---
name: comp-sheet
description: 共有 GUI スプレッドシート（comp-sheet）を使って、ユーザーとリアルタイムに Excel 表の作成・編集・集計・突き合わせ・行バッチ処理（comp_sheet_batch の next/submit ループ）および GUI チャットのライブ待受（comp_sheet_listen）を行うスキル。
---

# comp-sheet 共同表操作・行バッチ処理スキル

ユーザーと 1 つの表 GUI を共有し、Excel ブック（`.xlsx` / `.xlsm` / `.csv`）の作成・編集・並べ替え・重複まとめ・集計・別表との突き合わせ（`lookup`）・CSV 書き出し、およびホスト AI による行ごとのバッチ処理を行うための手順と作法。

## 1. 利用可能な MCP ツール（8 本）

| ツール | 役割 |
|---|---|
| `comp_sheet_docs` | 処理文書の一覧（`list`）・開く（`open`）・新規作成（`new`）・履歴（`history`）・版戻し（`revert`）・取り消し／やり直し（`undo`/`redo`）・GUI 窓表示（`open_ui`） |
| `comp_sheet_read` | 現在の処理盤（ブック・シート・見出し・指示・読む列／書く列・資料・表プレビュー）・直近チャット・選択行を取得 |
| `comp_sheet_write` | `ops`（`set`）と `base_revision` を渡して処理盤（指示・読む列・書く列・絞り込み等）を更新 |
| `comp_sheet_reply` | GUI の会話欄へ返答（Markdown）とチェックポイントを返す |
| `comp_sheet_listen` | GUI 側からのユーザー発言や行バッチ処理開始イベントをライブ待受する |
| `comp_sheet_materials` | 参考資料・専門作法の一覧・追加・閲覧・検索・ピン留め |
| `comp_sheet_table` | 表そのものの状態確認（`status`）・外で作った xlsx の反映と検査（`sync`）・作成／編集／集計／突き合わせ（`edit`）・別シート／別ブック読取（`read`）・CSV 書き出し（`export_csv`） |
| `comp_sheet_batch` | 行ごとのバッチ処理の進捗確認（`status`）・開始（`start`）・チャンク取得（`next`）・結果書戻し（`submit`）・中断（`cancel`） |

## 2. 2 つのレーンの使い分け

| レーン | いつ | やり方 |
|---|---|---|
| 自由制作 | 新しく作る・シート構成や書式ごと作り直す | `.xlsx` を自分で直接作る・書き換える → `comp_sheet_table(action="sync")` |
| 安全差分 | 既存のブックの一部を直す・人が手を入れた後 | `comp_sheet_table(action="edit", ops=[...])` |

**自由制作レーンの手順**

1. `comp_sheet_table(action="status")` で今のブックのパス（`book`）と `pending_writes` を見る。書き込み待ちがあるブックは作り直さない（Excel を閉じて書けてから）。
2. Python などで xlsx を書く。今のブックを書き換えても、別のファイルに作ってもよい。
3. 今のブックなら `comp_sheet_table(action="sync")`、別のファイルなら `comp_sheet_table(action="sync", path="<フルパス>")` を呼ぶ。盤と GUI がその中身に替わる。前のブックはそのまま残る。行バッチの実行中は断られる。
4. 返りを確かめる。
   - `issues`: エラーの値・計算済みの値が無い式・見出しの抜けと重なり。直して、もう一度 sync する。openpyxl で書いた式は値を持たないので、Excel で開いて保存するまで GUI では空に見える。
   - `human_edits_changed`: 人が GUI で直したセルの値が、外の書き換えで変わった所（`was` → `now`）。自分の書き換えが原因なら `action="edit"` の `set_cells` に `sheet` を付けて `was` に戻す。人が Excel で直した値なら触らない。

sync はブックに何も書かない。呼び忘れても、GUI が開いていれば数秒で読み直すが、検査の結果は sync でしか返らない。人が Excel で保存した変更も同じ仕組みで GUI に出る。

## 3. 基本ワークフロー

### A. 表の作成・編集・集計・突き合わせ
1. `comp_sheet_read` または `comp_sheet_table(action="status")` で現在開いているブック・シート・見出しを確認する。
2. 文書が開いていなければ `comp_sheet_docs(action="list")` で確認し、`open` または `new` で開く。
3. 表の作成・変更は `comp_sheet_table(action="edit", ops=[...])` に op 配列を 1 回で渡す：
   - 新規作成: `create_table`
   - 行・列・セル操作: `add_rows`, `delete_rows`, `set_cells`, `add_column`, `delete_column`, `move_column`
   - 並べ替え・重複まとめ・集計: `sort`, `dedupe`, `aggregate`
   - 別シート／別ブックとの突き合わせ: `lookup`（`take` で列取込、`mark` で不一致マーク）
   - 人が開いたブックの元シートを直接書き換える依頼のときだけ `sheet="<開いているシート名>"` を明示する（未指定時は安全のため元シート保護が働く）。
4. 同じブックの別シートや別ブックの中身を読むときは `comp_sheet_table(action="read", sheet=..., path=..., start_row=...)` を使う。
5. CSV 出力は `comp_sheet_table(action="export_csv", sheet=..., where=..., columns=...)` を使い、返った `path` をそのまま伝える。

### B. 行バッチ処理（`comp_sheet_batch` の `next` / `submit` ループ）
GUI でユーザーが「▶ 試す」「▶▶ 全件を流してブックに書く」「↻ [要確認] だけ流し直す」を押したとき、または AI 自身が `comp_sheet_batch(action="start", mode="trial"|"all"|"redo")` を開始したとき：

1. **チャンク取得**: `comp_sheet_batch(action="next", limit=20)` を呼び、対象行の配列・`instruction`・`read_cols`・`write_cols`・`headers`・初回のみ添付される `references` を受け取る。
2. **各行の処理**: 指示と参考資料に従い、各行の `write_cols` に入れる値を生成する。迷う行は最善の推定を書きつつ、最後の書く列の先頭に `[要確認]` を付ける。
3. **結果の書き戻し**: `comp_sheet_batch(action="submit", results={"2": {"G": "分類A", "H": "理由..."}, ...})` を呼ぶ。
   - `mode="trial"` のときは画面に仮表示され、`.xlsx` は書き換えない。
   - `mode="all"` / `"redo"` のときは人が直接編集したセルを保護しつつ `.xlsx` へアトミックに書き戻される（Excel で開かれている場合はロック解除まで待機）。
4. **完了まで反復**: `submit` の返りで `finished: true` になるまでステップ 1〜3 を繰り返す。完了したら `comp_sheet_reply` で結果を簡潔に報告する。

## 4. ライブ待受モード（`comp_sheet_listen`）

ユーザーと GUI 上でリアルタイムに表を共同作業したい場合：

1. `comp_sheet_docs(action="open_ui")` で GUI 窓を開く。
2. `comp_sheet_listen(timeout=90)` で待機する。
3. GUI チャットからの依頼や、ユーザーが「▶ 試す／全件」ボタンを押した通知が届いたら即座に起床する。
4. 依頼に応じて `comp_sheet_table` / `comp_sheet_write` / `comp_sheet_batch`（`next` → `submit` ループ）を実行し、`comp_sheet_reply` で報告してから再度 `comp_sheet_listen` で待機を続ける。
