---
sprint_id: comp-sheet-20261213
version: 1
status: drafting
created_at: 2026-12-13T00:50:50+09:00
updated_at: 2026-12-13T00:50:50+09:00
domain_tags: [comp-sheet, excel, mcp, batch]
change_count_premise: 0
change_count_improvement: 0
---

# スプリントゴール

第2弾コンパニオン comp-sheet（Excel 表操作＋ホスト AI 行バッチ代替＋共有 GUI）の実装

## タスク

- [ ] comp-sdk に共通イベント起床口を追加（担当: AI）
- [ ] comp-sheet コア表操作・Excel I/O エンジン構築（担当: AI）
- [ ] comp-sheet アプリ本体・行バッチ MCP ツール・Web UI・Skill 構築（担当: AI）
- [ ] install.bat 実行と全テスト・実 stdio MCP E2E 検証（担当: AI）

## スコープ

comp-sdk への共通イベント通知口追加、comp-sheet/ の全表操作・Excel 読み書き・ホスト AI チャンク行バッチ処理（comp_sheet_batch）・Web UI・Skill の構築、install.bat と自動テスト・実 stdio MCP E2E 検証
事前にファイルパスは列挙しない。AIはタスク記述から判断し、迷ったら推奨で進めて判断一覧に書く（止まって聞かない）。

## 完了条件

- install.bat がエラー0で comp-sheet を自動導入・自己検査通過すること
- comp-sheet に旧名称・内部 LLM 依存・外部 CDN 参照が 0 件であること
- stdio MCP 経由の表作成・編集・集計・突き合わせ・行バッチ処理（next/submit）・Excel 書き戻し・GUI 同期が E2E で通ること

## 前提

- 内部 LLM を持たずホスト AI が MCP 経由で行バッチと表操作を担う

## 既知リスク

- {リスク}

## 変更ログ

- v1 [2026-12-13T00:50:50+09:00]: 初版
