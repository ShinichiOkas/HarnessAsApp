# HarnessAsApp 開発規約

## 1. プロジェクトの目的と設計原則

- **AI とユーザーの GUI 共同作業**: 1 つの GUI（盤）をユーザーと AI エージェント（Claude Code / Antigravity 等）が共有し、双方からリアルタイムに編集・対話するコンパニオンアプリ群を構築する。
- **特定ホストへの非依存**: 旧プロジェクト（Mnemo）とは無関係な独立スイートとする。パッケージ・識別子・UI 表記・環境変数に `mnemo` を持ち込まない。名称は `comp-<名前>`（例: `comp-graph`）、共通基盤は `comp-sdk`（`comp_sdk`）とする。
- **1 コンパニオン 1 フォルダー ＋ 共通部のくくり出し**:
  - ルート直下の `comp-<name>/` にアプリ固有の「盤の型・操作語彙」「専門知識 (`expertise/`)」「アプリ固有ツール」「固有描画 JS/CSS」だけを置く。
  - 複数アプリで共通になる機構（stdio MCP・単一オーナー IPC 相乗り・盤の版管理とキー単位衝突判定・会話記録・ライブ待受 `listen`・資料管理・UI キット注入・CSRF 保護・ネイティブ窓／ブラウザ起動・JSONL ログ）はすべて `comp-sdk/` に集約する。
- **内部 LLM クライアントを持たない**:
  - 各コンパニオンは LLM API を直接コールしない（API キーもプロバイダ設定も持たない）。
  - アタッチ先の MCP ホスト（Claude Code / Antigravity、およびその Subagent / Skill）が盤操作（`<prefix>_write` 等）と GUI チャット応答（`<prefix>_reply` / `<prefix>_listen`）を担う。
- **MCP サーバーは stdio のコマンド実行型のみ**:
  - MCP トランスポートは標準入出力（stdio）のみを提供する（HTTP 系 MCP は提供しない）。`stdout` には JSON-RPC メッセージ以外を一切出力してはならない（ログは `app.jsonl` と `stderr` のみ）。
  - MCP セッション起動時（`tools/list` 取得時）には勝手に窓を開かず（Lazy GUI）、操作時に開く。窓の「×」閉じでは MCP 接続を切らず `hide` とし、親プロセスの `stdin` EOF で終了する。
- **完全オフライン UI**:
  - フロントエンド資産（CSS/JS/KaTeX/marked/vis-network 等）はすべて同梱し、外部 CDN（`http://` / `https://`）を一切参照しない。
- **Dual-Lane 設計（共有ステージ ＋ 安全差分）**:
  - 親エージェント（Antigravity / Claude Code 等）の表現力や制作自由度を狭い MCP 操作スキーマで縛らない。
  - **自由制作レーン**: 新規作成や大幅リデザインでは、親エージェントが制約ゼロで成果物ファイル（`.pptx` / `.xlsx` 等）を直接生成・更新し、コンパニオンの `sync`／ファイル監視を通じて共有 GUI 反映・レンダリング・自動品質検査を回す。
  - **安全差分レーン**: 既存ファイルや人間が手直しした後の部分修正では、コンパニオンの保護要素ガード付き操作ツール（`operations` 等）で安全に差分適用する。

## 2. 環境構築と実行ルール（厳守）

- **環境は `install.bat` で作る**:
  - リポジトリ直下の `install.bat` が唯一の環境構築手段である。手で `pip` を叩いたり、システムの Python でテストやスクリプトを代用したりしてはならない。
  - 新しい `comp-*` フォルダーを追加した後は `install.bat` を流して `venv` に editable install し、自己検査を通す。
- **本番データ領域をテストで汚さない**:
  - 既定のユーザーデータ領域（`~/.comp-apps/`）を自動テストで読み書きしてはならない。テストでは必ず `COMP_APP_HOME` または `COMP_APP_DATA_DIR` に一時ディレクトリを渡すこと。
- **exe ビルド・インストール時のパス規則**:
  - 将来 exe をインストールするスクリプトを作る場合、インストール先は ① `-InstallDir` 引数 → ② 環境変数 `AGENT_INSTALL_DIR` → ③ 既定 `%USERPROFILE%\.local\bin` の順で決める（`C:\bin` 等のマシン固有パスを既定に焼き込まない）。
- **UI ファースト**:
  - 利用者が触る口（GUI 窓 ＋ MCP ツール入口）が動作する最小骨格から作り、正常系 → 準正常系・異常系 → 品質の順に進める。

## 3. 永続指示ファイルの同期

プロジェクトルートの `CLAUDE.md` と `GEMINI.md` は同一の内容を保持する。一方を更新した場合は必ずもう一方にも反映（コピー）すること。

## 4. スプリントの現在地管理

Pair Agent の現在地ポインタは作業ツリーごとに `.pair-agent/current/<鍵>-HarnessAsApp.json` で管理し、スプリント経過は `.pair-agent/sprints/<sprint_id>.json`、合意は `.pair-agent/agreements/` に記録する。
