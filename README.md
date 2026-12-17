# HarnessAsApp — AI × ユーザー共同作業コンパニオン MCP スイート

1 つの GUI（ホワイトボード・キャンバス・エディタ）をユーザーと AI エージェント（Claude Code / Antigravity 等の汎用 MCP ホスト）が共有し、双方から同時にアプローチして共同作業するための **stdio 型 MCP サーバー兼デスクトップアプリ群** です。

アプリ自身は内部に LLM クライアントや API キーを一切持たず、アタッチ先のハーネス（Claude Code / Antigravity）自身が MCP を介してドメイン操作と GUI チャット応答を担います。

## アーキテクチャとルール

層の持ち場・データの流れ・守るルール・新しいコンパニオンの作り方は **[docs/architecture.md](docs/architecture.md)** にあります。ルールを守れているかは次のコマンドで確かめます（`pytest` でも同じ検査が走ります）。

```bat
venv\Scripts\python.exe scripts\check_architecture.py
```

## リポジトリ構成

コンパニオン 1 つにつき 1 フォルダーとし、全アプリ共通の基盤（MCP サーバー・単一オーナー IPC 相乗り・盤と版管理・会話ログ・資料・オフライン UI キット・ネイティブ窓ランチャー）は `comp-sdk/` に集約しています。

```text
HarnessAsApp/
├── install.bat          # 環境構築（venv 作成・comp-sdk と全 comp-* アプリの editable install・自己検査・静的なルール検査）
├── .mcp.json            # Claude Code 用 MCP 接続設定
├── docs/architecture.md # アーキテクチャと、全コンパニオンが守るルール
├── scripts/             # 稼働中プロセス検査・環境自己検査（install.bat 用）・アーキテクチャ検査
├── comp-sdk/            # 全コンパニオン共通 SDK（import 名: comp_sdk）
├── comp-graph/          # コンパニオン第1弾: 連関図・構造図の共同編集（コマンド: comp-graph）
├── comp-sheet/          # コンパニオン第2弾: Excel 表操作・集計・突き合わせ・行バッチ処理（コマンド: comp-sheet）
├── comp-slide/          # コンパニオン第3弾: ストーリーボード設計・PowerPoint(PPTX)生成・編集・プレビュー（コマンド: comp-slide）
├── comp-write/          # コンパニオン第4弾: Markdown 共同執筆・段落差分編集・画像管理・埋め込み書出（コマンド: comp-write）
├── comp-note/           # コンパニオン第5弾: ローカル RAG 索引・検索・出典付き要約/レポート/FAQ・共同編集（コマンド: comp-note）
├── comp-pad/            # コンパニオン第6弾: 何でも放り込むメモ箱・AI の仕分け・検索（コマンド: comp-pad）
└── tests/               # SDK および各コンパニオンの自動テストスイート
```

## セットアップ

```bat
install.bat
```

`install.bat` だけで仮想環境 `venv\` の作成、`comp-sdk` およびリポジトリ直下のすべての `comp-*` アプリのインストール、環境の自己検査と、アーキテクチャの静的な検査まで完了します（手で `pip` を叩かないでください）。`install.bat comp-<名前>` なら、`comp-sdk` とそのアプリだけを入れ直します。どちらも、`pyproject.toml` に書いた依存（extra を含む）が 1 つでも入っていなければ、名前を出して失敗します。

## MCP ホストへの接続方法

MCP サーバーは **stdio のコマンド実行型** で動作します（HTTP トランスポートは提供しません）。セッション開始時点ではウィンドウを開かず（Lazy GUI）、AI が文書を開くか `open_ui` を呼んだ時点で自動的に GUI が立ち上がります。

### Claude Code (`.mcp.json`)

```json
{
  "mcpServers": {
    "comp-graph": {
      "command": "<このリポジトリの絶対パス>/venv/Scripts/python.exe",
      "args": ["-P", "-m", "comp_graph_app", "--workspace", "."]
    }
  }
}
```

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "comp-graph": {
      "command": "<このリポジトリの絶対パス>/venv/Scripts/python.exe",
      "args": ["-P", "-m", "comp_graph_app", "--workspace", "."]
    }
  }
}
```

## 単体起動・CLI オプション

人が先に GUI を開いて作業を始め、後から起動した Claude Code / Antigravity が同じ開いている GUI プロセスへ自動相乗り（Single-Owner IPC）することもできます。

```bat
venv\Scripts\python.exe -m comp_graph_app --open-on-start --workspace .
venv\Scripts\python.exe -m comp_pad_app --open-on-start --scratchpad
```

- `--workspace <dir>`: 図ファイルを保存・一覧する作業フォルダー（省略時は `--scratchpad` 相当のユーザー領域 `~/.comp-apps/<app-id>/data/`、または指定ディレクトリ）。
- `--scratchpad`: ワークスペースではなく個人スクラッチパッド（`~/.comp-apps/<app-id>/data/`）を住み家にする。
- `--open-on-start`: 起動と同時に GUI 窓を開く（MCP ホストからの stdio 起動時は省略＝必要時に自動で開く）。
- `--ui <auto|window|browser|headless>`: GUI 表示方式（既定 `auto`: `pywebview` の窓で開き、無い環境ではブラウザに自動フォールバック）。

## テスト実行

```bat
venv\Scripts\python.exe -m pytest -q
```
