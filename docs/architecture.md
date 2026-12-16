# HarnessAsApp アーキテクチャとルール

この文書は、`comp-sdk` とすべての `comp-*` が守る構造とルールを定める。ルールには番号があり、番号ごとに検査がある。

```powershell
venv\Scripts\python.exe scripts\check_architecture.py                   # 全フォルダー
venv\Scripts\python.exe scripts\check_architecture.py --only comp-note  # 1 フォルダーだけ
```

違反は `パス:行: 番号 説明` の形で出る。同じ検査が `pytest` の `tests/test_architecture.py` でも走る。`install.bat` は最後に、アプリを起動しない検査（`--static`）だけを走らせ、違反があれば失敗で終わる。

**ルールに例外は作らない。** 検査が赤くなったら実装を直す。検査には、違反を見逃す一覧・無視コメント・アプリごとの切り替えが無く、足してもいけない。ルール自体が間違っていると分かったときは、この文書と検査を同じコミットで変え、全アプリに同じように当てる。

## 1. 全体像

AI エージェントと人が、1 つの GUI の盤を同時に編集する。アプリの中に LLM は無く、考えるのは接続してきた MCP ホスト（Claude Code・Antigravity 等）である。

```text
  MCP ホスト（AI）                                     人
      │ stdio（JSON-RPC）                              │ 操作
      ▼                                                ▼
┌───────────────────────────── 本体プロセス ──────────────────────────────┐
│ comp-<name>   盤の型と op ／ 専門知識 ／ 固有ツール ／ 固有の描画（web/）  │
│ ───────────────────────── 公開 API（App ほか）──────────────────────────  │
│ comp_sdk      MCP サーバー ／ 盤・版・衝突判定 ／ 会話・待受 ／ 資料       │
│               住み家と保存 ／ GUI の HTTP ／ 相乗り（IPC）／ ログ          │
└──────────────────────────────────────────────────────────────────────────┘
      ▲ 127.0.0.1 の HTTP（トークン付き）              │ 子プロセス
      │                                                ▼
  2 つ目以降の MCP プロセス（中継だけ）           pywebview の窓（無ければブラウザ）
```

### 層と持ち場

| 層 | 場所 | 持つもの | 持たないもの |
|---|---|---|---|
| 共通基盤 | `comp-sdk/src/comp_sdk/` | 下の「SDK が持つ機構」 | 特定のアプリの知識 |
| UI キット | `comp-sdk/src/comp_sdk/assets/` | 殻 `CompScribe`（会話・資料・履歴・保存表示）、`CompClient`、色と部品、Markdown・数式、Markdown の盤の面（`md-editor`） | アプリ固有の描画 |
| アプリ | `comp-<name>/comp_<name>_app/` | 盤の型（`empty`・`apply`・`diff` など）、op の語彙、固有の MCP ツール、専門知識 | サーバー、窓、保存、会話、環境変数の解釈 |
| アプリの画面 | `comp-<name>/web/` | 盤の中身の描画と操作 | 会話欄、通信、外部 URL |
| AI への手引き | `comp-<name>/skills/comp-<name>/SKILL.md` | ツールの一覧と作業の手順 | 実装 |

**SDK が持つ機構**: stdio の MCP サーバー、共通 MCP ツール 6 本（`docs`・`read`・`write`・`reply`・`listen`・`materials`）、盤の版管理とキー単位の衝突判定、会話の記録と待受、資料、住み家（保存・外部変更の取り込み・書き出し）、盤とは別の成果物ファイルの見張り（`app.artifacts`）、壊れない書き込みと書き出し先の決め方（`comp_sdk.files`）、増えた分だけ読み直す索引と検索（`comp_sdk.text_index`）、GUI の HTTP サーバーと CSRF 保護、UI キットの差し込み、窓、単一オーナーと相乗り、JSONL ログ、Markdown の盤（`comp_sdk.markdown_board`）と、そのアプリが共通に要る書き出し・外部ファイルの取り込み・専門知識の組み立て（`comp_sdk.markdown_app`）、プレビューと直接編集の面（UI キットの `md-editor`）。

どちらに置くか迷ったら、「2 つ目のアプリも同じ物が要るか」で決める。要るなら SDK に置く。

### プロセスとデータの流れ

1. **起動**: MCP ホストが `python -P -m comp_<name>_app --workspace .`（作業の文脈に属さないアプリは `--scratchpad`。下の「データの置き場」）を起こす。この時点で窓は開かない。
2. **オーナーを決める**: 住み家ごとの `owner.lock` を取れたプロセスが本体になり、接続先を `instance.json` に書く。取れなかったプロセスは窓も盤も持たず、ツール呼び出しを本体へ中継する。人が先に GUI を開いていても、AI は同じ盤につながる。
3. **最初に使う**: 人が窓を開くか、AI が盤や固有ツールを使うと、その時に 1 度だけ最初の文書を作る（住み家に文書が 1 つも無いときだけ）。起動しただけ、AI が一覧を見ただけでは作らない。AI が名前を付けて文書を作ったときは、その文書だけができる。
4. **窓を開く**: AI が文書を開くか `open_ui` を呼ぶと、本体が窓を子プロセスとして開く。窓の × は隠すだけで、MCP の接続は切れない。
5. **盤を変える**: 人は `POST /api/tools/<名前>`（CSRF トークン必須）、AI は MCP から、同じツールを呼ぶ。`write` には読んだ時点の `base_revision` を添える。別の人や AI が同じキーを先に変えていれば拒否され、違うキーなら両方が残る。
6. **人から AI へ**: 会話の発言は待ち行列に入り、AI の `listen` を起こす。アプリの出来事は `app.notify_agent(...)` で同じ列に入る。
7. **保存する**: 盤の変更は自動で住み家のファイルに書かれる。外部でファイルが変わると SDK が 2 秒ごとの見回りで見つけ、アプリの `diff` で変わった所だけを取り込む（下の「外で書かれたファイルの取り込み」）。
8. **終わる**: ホストが stdin を閉じると、本体は窓を閉じて終了する。

### アプリが使う公開 API

アプリは次の口だけで SDK を使う。`comp_sdk` から import できる名前は `comp_sdk.__all__` がすべてである。

| 用途 | 口 |
|---|---|
| 盤の op と型 | `Op`・`Doc`・`OpFailure`・`REPLACE_ACTION`・`WILDCARD_KEY`・`CHAT_KINDS`・`ExpertiseSpec` |
| 断る | `ToolRefused(文)`。文書が開いていないときの文は `no_doc_message(prefix)` |
| 画像を返す | `ToolImage(data, mime, info)`。ツールの返り値の型を `dict[str, Any] \| ToolImage` と書く。AI には見える画像として、画面には `data_uri` つきの JSON で届く |
| 組み立て | `app.gui`・`app.whiteboard`・`app.expertise`・`app.tool`・`app.human_tool`・`app.serve_data` |
| 最初の文書 | `app.whiteboard(first_doc="無題", ...)`。作る時機は SDK が決める |
| 時機 | `@app.on_start`（起動時。文書はまだ無いことがある）、`@app.on_first_use`（最初に使われた時に 1 度。最初の文書が決まった後）、`@app.on_stop` |
| 設定 | `app.ui_mode`（`auto`・`window`・`browser`・`headless`。`--ui` が反映される）、`app.environ`（読み取り専用。アプリ固有の環境変数はここから読む） |
| 置き場 | `app.data_dir`・`app.home`・`app.workspace_dir`・`app.bundled_path(rel)` |
| データの URL | Python は `app.data_url(name, rel, version=None)`、JS は `CompClient.dataUrl(name, path, version)`。`name` は `serve_data` に渡した名前 |
| 盤・会話・資料 | `app.board`・`app.materials`・`app.whiteboard_instance`（`.chat`・`.pulse`。AI がいるかは `.presence()`: 待ち受け中なら `.listening`、直前まで働いていれば `.active` に `agent`）、AI への知らせは `app.notify_agent(文)` |
| 外のファイルの取り込み | 盤の型に直した文書を `await app.home.merge_outside(doc, by="agent", note="")` に渡す。住み家のファイルは SDK が自分で取り込む。返り値の `message()` は、残した物・当てなかった物・上書きした物を伝える文（無ければ空） |
| 盤とは別の成果物ファイル | `app.artifacts`。読む直前に `look = app.artifacts.look(path)`、読めたら `accept(look)`（外で変わっていたら真）。自分で書くときは `with app.artifacts.writing(path):` で囲む。気づき方は、呼ばれたときに見る `check(path, read, busy=)` か、見回り続ける `follow(current, read, every=2.0)` のどちらか |
| ファイルを書く | `comp_sdk.files` の `write_json(path, obj)`・`write_atomic(path, data)`、ライブラリに書かせるときは `with replacing(path) as tmp:`（どれも、途中で失敗しても前のファイルが残る）。丸ごと入れ替える前の版は `keep_generation(path, folder, keep=)` で残す。書き出しは `export_target(path, suffix)`・`write_export(target, data)`・`safe_stem(name, default)`。行き先の指定が無ければ `app.home.write_export(名前, data)`（住み家の `exports/`。フォルダーごと書き出すときの場所は `app.home.exports_dir`） |
| たくさんの文から探す | `comp_sdk.text_index` の `TextIndex(path, target_chars=, max_chars=)`。何を 1 項目とし、どの集まり（フォルダー・月など）に入れるかはアプリが決め、`update(group, items, full=)` に今ある項目をすべて渡す。項目は `Item(key, stamp, read)`（`stamp` が前と同じなら `read` を呼ばない）か、手元の文なら `Item.of(key, text)`。無くなった項目は索引からも消える。探すのは `search(query, groups=, top_k=, keep=)`（日本語は 2 文字ずつの BM25）、ほかに `status`・`item_statuses`・`remove`・`close`。ディスクを待つので `asyncio.to_thread` で呼ぶ |
| 言葉が違っても見つける | `TextIndex(..., embedder=LocalEmbedder())`（`comp_sdk.embedding`）。`update` の後に `embed_next(groups, limit=)` を 0 が返るまで呼ぶと、まだの分だけがベクトルになる（1 回ごとに保存）。`search_meaning(query, groups=, top_k=, keep=)` で探す。まだの集まりは `without_vectors(groups)`。モデルはスイートで 1 つに決めてあり、別のモデルで作った索引は断る。使うアプリは `pyproject.toml` の依存を `comp-sdk[semantic]` にする。モデルは `LocalEmbedder(cache_dir)` から読む。既定の置き場は消えることのある一時フォルダーなので、アプリは `app.data_dir / "models"` を渡す（一時フォルダーに同じモデルがあれば、そこから写す）。`download=True` のときだけ取りに行く。1 かたまりの先頭 128 トークンほどしか見ないので、`target_chars` を小さくする |
| Markdown のアプリ | `comp_sdk.markdown_board`（`whiteboard_kwargs(format=, scratchpad=)` ほか）、`comp_sdk.markdown_app` の `MarkdownFiles(app, max_bytes=, encode=None, decode=None)`（`.export(path="")`・`.sync(source_path)`）・`expertise_kwargs(package, name=, system=, ops_notes=)`・`op_json(op)` |
| 窓の小さい画面 | `comp_app.json` の `ui.scribe` に `"panels": "folded"`（文書の型だけ）。会話・履歴・資料・文書の操作が右上の ☰ の中に入り、窓のすべてを盤に使える。タイトルバーの空きは `CompScribe.mount` の `titlebar(el)` で使う |
| Markdown の画面 | `comp_app.json` の `ui.kit` に `md-editor` を足すと使える。`CompMdEditor.create({...})` の `render` と `highlight` を `CompScribe.mount` に渡す |
| 頁の小物 | `CompDom.el`（要素を組み立てる）・`CompDom.esc`（HTML に埋め込む）・`CompDom.toast`（少しの間だけ出る知らせ。残す知らせは `CompScribe.say`） |
| 画面 | `CompScribe.mount`・`write`・`busy`・`select`・`say`・`refresh`、`CompClient.callTool`・`dialog`・`window` |

`App` を受け取らない下位のモジュールには、`app.environ` の値や `app.data_url` を引数で渡す。`on_first_use` の中から自分の MCP ツールを呼ぶ必要は無い（中の処理を直接呼ぶ）。

### Dual-Lane（自由制作と安全差分）

| レーン | いつ使うか | 流れ |
|---|---|---|
| 自由制作 | 新規作成、大幅な作り直し | AI が成果物のファイル（`.pptx`・`.xlsx`・`.md` 等）を直接作る → `sync` かファイル監視で盤へ反映 → 描画と品質検査 |
| 安全差分 | 既存の物、人が手直しした後の物 | 盤の op（`write`）か固有ツールの操作で、変える所だけを変える。人が変えた所は守る |

盤の文書そのものが成果物のアプリ（Markdown・図）は、住み家のファイルを書き換えれば SDK の監視で反映される。盤とは別のファイルが成果物のアプリ（PPTX・Excel）は、そのファイルを取り込む口をアプリが持つ。外で変わったことに気づく仕組みは自分で作らず、`app.artifacts` を使う。

- 自分の書き込みは外の変更に数えない。まだ読んでいない外の変更は、自分が書いた後も「変わった」まま残る。
- 使用中や書きかけで読めないファイルは、次の回にもう一度読む。読めないままなら、`follow` は間隔を広げていく。
- 見るのは更新時刻と大きさで、初めて見たファイルは今の形を受け入れる。アプリが止まっていた間の変更には気づかないので、AI は書き終えたら `sync` を呼ぶ。
- 成果物を丸ごと入れ替える操作は、前の版の写しを残し、その場所を返す（R02）。

### 外で書かれたファイルの取り込み

外の書き手は、少し前に読んだ写しをもとに書いていることがある。SDK はファイルの中身から「どの版をもとに書かれたか」を推し量り、その版との差だけを当てる。住み家のファイルにも `MarkdownFiles.sync` にも同じ仕組みが働く。

| 外のファイル | 結果 |
|---|---|
| 今の版をもとに変えた・消した | そのまま当たる |
| 人の変更より前の写しをもとに変えた | 人の変更は残り、外の変更も当たる。同じ所を変えていれば人の版が残る。画面の知らせと会話の両方に出る |
| 一から書き直した（もとの行を半分も残していない） | そのまま当たる。上書きした人の変更と、戻せる版の番号が知らせに出る |
| 人の直前の変更だけを取り消した、人が足した段落を似ていない文に差し替えた | 古い写しと見分けられないので、人の変更が残り、知らせに出る。本当に取り消すときは盤の op か履歴を使う |

守るのは人の変更である。AI がツールで変えた所は、外のファイルで消せる。`diff` が無いアプリは、古い写しかもしれないファイルでは置き換えず、どちらを残すかを人に聞く。

アプリの側の条件は 2 つ。`diff` は変わった物ごとの op を返す（一覧を丸ごと差し替える op にすると、別の物を直した人の変更まで巻き込む）。`touches` は、丸ごと差し替える op が中の物すべてに触れると答える。

### データの置き場

| 置き場 | 中身 |
|---|---|
| `app.home`（住み家） | 文書のファイル。`--workspace` の指定があればそのフォルダー、無ければ `app.data_dir` の下。書き出しは住み家の `exports/` |
| `app.data_dir` | アプリのデータ。`scribe/` に履歴・会話・資料・ごみ箱（SDK が管理） |
| `app.log_dir` | `app.jsonl`（1 MB × 世代 3） |
| `app.run_dir` | `owner.lock`・`instance.json`・窓の位置 |

既定は `~/.comp-apps/<アプリ id>/` の `data`・`logs`・`run`。`COMP_APP_HOME` は `~/.comp-apps` を、`COMP_APP_DATA_DIR` は `data` そのものを差し替える（このときログと実行情報はその中の `_logs`・`_run`）。`COMP_APP_WORKSPACE` と `COMP_APP_UI` は `--workspace` と `--ui` の既定値になる。これらの変数を読むのは SDK だけである。

住み家は、文書が作業の文脈に属するかで決める。

- **作業の中で使う文書は作業フォルダー**（`--workspace .`）: graph・note・sheet・slide・write。成果物はその作業のファイルと一緒にある。
- **作業と関係なくためる物は個人フォルダー**（`--scratchpad`）: pad。どの作業フォルダーから開いても同じメモ箱になる。添付や設定も `app.data_dir` に置く。

## 2. 検査で守るルール

### 構造

| 番号 | ルール | 理由 | 検査の見方 |
|---|---|---|---|
| **S01** | 1 アプリ 1 フォルダーとし、§4 の必須ファイルをそろえる | どのアプリも同じ場所に同じ物があれば、作る側も直す側も迷わない | ファイルの有無 |
| **S02** | 名前と版を一致させる。フォルダー名 = `comp_app.json` の `id` = `pyproject.toml` の名前 = コマンド名。`tool_prefix` は `comp_<name>`、`entry` は `comp_<name>_app` | ツール名・起動方法・データの置き場が、すべて名前から決まるため | 各ファイルの値を突き合わせる |
| **S03** | `.mcp.json`・README の構成図・stdio で起動する E2E テストに登録する | 作っただけで、つながらず試されないアプリを残さない | 登録の有無 |

### 依存の向き

| 番号 | ルール | 理由 | 検査の見方 |
|---|---|---|---|
| **D01** | アプリはほかのアプリを import しない。SDK は特定のアプリを名指ししない | 依存の向きは「アプリ → SDK」だけ。1 つ直してほかが壊れるのを防ぐ | import と SDK の文字列 |
| **D02** | SDK は公開 API だけを使う。`comp_sdk._*`、`app._*`、`CompScribe._*`、`App` に無い属性に触れない。足りなければ SDK に公開口を足す | SDK の中身を変えてもアプリが壊れないようにする | import・属性・`getattr` |
| **D03** | SDK の HTTP 経路（`/_sdk/`・`/api/tools`・`/_ipc/`）をアプリに書かない | 経路と CSRF は SDK の持ち物で、変わりうる | 文字列（コメントは除く） |
| **D04** | MCP サーバー・HTTP サーバー・窓のライブラリをアプリで import しない | SDK の持ち場を二重に作らない | import |
| **D05** | 同じ実装を 2 か所に置かない。2 つ目が要るときは SDK へ移し、両方から使う | 片方だけ直されて食い違うのを防ぐ | 2 つのフォルダーで、コードが 8 行以上続けて同じ（空白・コメントは無視） |

### LLM を持たない

| 番号 | ルール | 理由 | 検査の見方 |
|---|---|---|---|
| **L01** | LLM のクライアント・API キー・接続先を持たない | 考えるのは MCP ホストの役目。鍵と費用をアプリに持ち込まない | import・依存・文字列 |

### MCP と起動

| 番号 | ルール | 理由 | 検査の見方 |
|---|---|---|---|
| **M01** | `stdout` に書かない。`print` も使わない | `stdout` は JSON-RPC の通り道で、1 行混ざると通信が壊れる | `print` と `sys.stdout` への出力 |
| **M02** | 起動しただけでは窓を開かない（`open_on_start=False`） | ホストは使わないアプリも起動する | 指定の値 |
| **M03** | MCP のトランスポートは stdio だけ | 待ち受ける口を増やさない | HTTP 系 API の使用 |
| **M04** | stdio で起動して応答し、stdin が閉じたら終了する | 実際につながることと、プロセスを残さないことを保証する | 本物のプロセスを起こし、終了まで `stdout` を全行読む |
| **M05** | MCP に出すツールは合計 8 本まで（共通 6 ＋ 固有 2）。名前は `comp_<name>_` で始め、すべて SKILL.md に載せる。人だけの操作は `app.human_tool` にする | ツールが多いほど AI は選び間違える | `tools/list` の結果 |
| **M06** | 起動しただけでは、作業フォルダーにもスクラッチパッドにも文書を作らない。最初の文書は `app.whiteboard(first_doc=)` に任せ、`on_start` では作らない | ホストは使わないアプリも起動する。人のリポジトリに頼まれていないファイルを残さない | 空の作業フォルダーと、空のスクラッチパッドで起動・終了し、文書が増えていないかを見る |

### データとログ

| 番号 | ルール | 理由 | 検査の見方 |
|---|---|---|---|
| **P01** | 置き場は `app.data_dir`・`app.home`・`app.workspace_dir` から得る。ユーザーのホームや `~/.comp-apps` を自分で組み立てない | テストや別の住み家の指定が効かなくなり、本番データを壊す | 文字列・API と、実行時の書き込み |
| **P02** | 環境変数をアプリで直接読まない | `build_app(environ=)` と CLI の指定が無視される | `os.environ`・`os.getenv` |
| **P03** | ロガーは `logging.getLogger(__name__)` か `app.logger` | 名前がそろっていないと、記録先につながらない | `getLogger` の引数 |
| **P04** | アプリのどのモジュールの記録も `app.jsonl` に届く | 届かない記録は、不具合のときに役に立たない | 実際に起動し、記録がファイルにあるかを見る |

### 画面

| 番号 | ルール | 理由 | 検査の見方 |
|---|---|---|---|
| **U01** | 画面の資産はすべて同梱し、外部 URL を参照しない | ネットワークが無くても動く | 外部 URL。同梱した第三者のファイルは、読み込みを起こす書き方だけを見る |
| **U02** | 画面は共通の殻 `CompScribe.mount(...)` で組む | 会話・資料・履歴・保存表示を、どのアプリでも同じ操作にする | `ui.kit` と呼び出し |
| **U03** | UI キットの一覧にある資産がすべて実在する | 欠けると全アプリの画面が壊れる | ファイルの有無 |

### 専門知識・名前・テスト・文書

| 番号 | ルール | 理由 | 検査の見方 |
|---|---|---|---|
| **E01** | `expertise/rules/*.md` の本文は操作ガイド（`comp://<id>/guide`）に載る。`app.expertise(knowledge_dir=)` を渡せば SDK が名前の順に載せる。詳しい資料は `expertise/reference/*.md` に置き、`materials` で読ませる | 書いただけで AI に届かない作法は、無いのと同じ | ガイドを実際に読み、本文が入っているかを見る |
| **N01** | 旧プロジェクトの名前を、識別子・表示・設定に残さない | 独立したスイートである | 文字列 |
| **T01** | テストは一時の `COMP_APP_HOME` か `COMP_APP_DATA_DIR` で動かす | 利用者の本番データを読み書きしない | テストの中の指定 |
| **G01** | `CLAUDE.md` と `GEMINI.md` は同じ内容。どちらも README も、この文書を指す | どのエージェントも同じルールで動く | 内容の比較 |
| **G02** | この文書の番号と検査の番号を一致させる | 検査の無いルールと、文書に無い検査を残さない | 番号の突き合わせ |

## 3. 人が見るルール

機械では正しく判定できないもの。レビューで確かめる。

| 番号 | ルール | 見るところ |
|---|---|---|
| **R01** | Dual-Lane の両方を持つ | 成果物のファイルを AI が外で作り直したとき、操作なしか `sync` 1 回で盤と画面に出るか。SKILL.md に両方の使い分けがあるか |
| **R02** | 人が変えた所を AI の操作で消さない | 固有ツールが `base_revision` か保護の判定を通るか。`on_conflict="drop"` で落とした変更を返り値で伝えているか。`diff` が変わった物ごとの op を返すか（§1「外で書かれたファイルの取り込み」）。時間のかかる処理の後に、始めたときの古い盤で人の編集を上書きしないか。成果物のファイルを丸ごと入れ替えるとき、前の版が残るか |
| **R03** | 書き方が違っても、同じ役目の仕組みを 2 つのアプリに置かない | D05 は同じ行の並びしか見つけない。初期文書の作成・外部ファイルの取り込みと見張り・書き出し・ファイルへの保存・画面の知らせのような役目が重なっていないか。SDK の口は §1 の表にある |
| **R04** | 画面から先に作る | 利用者が触る口が動く骨格 → 正常系 → 異常系 → 品質の順になっているか。中身が無い口は「未実装」と答えるか |

## 4. 新しい `comp-<name>` を作る手順

必須のファイル（S01）:

```text
comp-<name>/
├── comp_app.json                    id・tool_prefix・entry・版・ui.kit
├── pyproject.toml                   依存は comp-sdk と、固有に要るものだけ
├── comp_<name>_app/
│   ├── __init__.py
│   ├── __main__.py                  main() が build_app().run() を呼ぶだけ
│   ├── app.py                       build_app(environ=None, root=None) -> App
│   ├── expertise.py                 app.expertise(...) に渡す値
│   └── expertise/rules/*.md         AI に必ず守らせる作法
├── web/index.html                   と、盤の中身を描く JS・CSS
└── skills/comp-<name>/SKILL.md
```

- [ ] 利用者が見る画面と、最初の使い方（何を打ち、何が出るか）を決める
- [ ] 上のファイルを最小の中身で置く。`build_app` は `app.gui` → `app.whiteboard` → `app.expertise` → 固有ツールの順に組む。最初の文書は `first_doc` に名前を渡す。Markdown の盤なら次の 3 つを使い、自分では書かない
  - 盤: `app.whiteboard(**markdown_board.whiteboard_kwargs(format=..., scratchpad=...), first_doc=...)`
  - 書き出しと取り込み・専門知識: `markdown_app.MarkdownFiles` と `markdown_app.expertise_kwargs`
  - 画面: `comp_app.json` の `ui.kit` に `md-editor`、頁で `CompMdEditor.create`
- [ ] 文書が作業の文脈に属するかで `--workspace .` か `--scratchpad` を選び（§1「データの置き場」）、`.mcp.json` と README の構成図に足す
- [ ] `tests/` に、stdio で起動して AI と GUI の両方から盤を変える E2E テストを足す
- [ ] `install.bat` を流す。最後の手順 [8/8] だけが失敗したら、環境はできていて、残りは違反の修正である
- [ ] `scripts\check_architecture.py --only comp-<name>` を違反 0 にする。検査側への登録は要らない（`comp-*` は自動で見つかる）
- [ ] `pytest` を全件通す
- [ ] 実際に窓を開き、最初の使い方を AI と人の両方から通す
- [ ] §3 の R01〜R04 を確かめる

SDK に足りない口があったら、非公開の部分に触れず、SDK に公開口を足してから使う。

## 5. ルールを足す・変える

1. `scripts/check_architecture.py` に検査を足す。静的な検査は、関数名を番号で始めて一覧に加える。
2. `tests/test_architecture.py` の `BROKEN` に、その検査が赤くなる例を足す。例の無い静的ルールはテストが落とす。
3. この文書の表に同じ番号の行を足す。機械で正しく判定できないものは `R` の番号で §3 に書く。
4. 既存のアプリが違反したら、同じ流れの中で実装を直す。
