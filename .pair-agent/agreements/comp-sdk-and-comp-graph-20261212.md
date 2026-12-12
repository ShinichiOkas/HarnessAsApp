---
sprint_id: comp-sdk-and-comp-graph-20261212
version: 1
status: drafting
created_at: 2026-12-12T21:24:24+09:00
updated_at: 2026-12-12T21:24:24+09:00
domain_tags: [mcp, gui, comp-sdk, comp-graph]
change_count_premise: 0
change_count_improvement: 0
---

# スプリントゴール

共通基盤 comp-sdk と第1弾アプリ comp-graph（stdio MCP + 共有 GUI）の初期化・構築

## タスク

- [ ] リポジトリ初期化と install.bat 構築（担当: AI）
- [ ] 共通基盤 comp-sdk（Python + オフライン UI キット）構築（担当: AI）
- [ ] comp-graph 構築（盤・自動整列・MCPツール・Web UI・Skill）（担当: AI）
- [ ] stdio MCP 通信と共有 GUI の自動テスト・実機検証（担当: AI）

## スコープ

HarnessAsApp リポジトリの初期化（install.bat・規約）、全コンパニオン共通の comp-sdk（stdio MCP・Single-Owner IPC・盤版管理・会話/ライブ待受・資料・オフラインUIキット・窓ランチャー）、および第1弾 comp-graph（1コンパニオン1フォルダー）の構築と自動検証
事前にファイルパスは列挙しない。AIはタスク記述から判断し、迷ったら推奨で進めて判断一覧に書く（止まって聞かない）。

## 完了条件

- install.bat がエラー0で完走し venv 環境自己検査を通過すること
- comp-sdk と comp-graph に旧プロジェクト固有名称・依存が残っていないこと
- stdio MCP 経由のツール呼び出しと GUI 側の操作が同一の盤上で版管理・双方向同期されること
- pytest 自動テストスイートが全件パスすること

## 前提

- MCP は stdio コマンド実行型のみとし内部 LLM クライアントは持たない

## 既知リスク

- stdio 標準出力へのログ混入による JSON-RPC 破損（stderr/JSONL 専用化と自動テストで防ぐ）

## 変更ログ

- v1 [2026-12-12T21:24:24+09:00]: 初版
