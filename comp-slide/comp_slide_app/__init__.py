"""comp-slide: ストーリーボード設計・PowerPoint(PPTX)生成・編集・プレビュー確認を行うコンパニオン。

- 共有ホワイトボード（`comp_sdk`）にストーリーボード・デッキメタデータ・スライド要約を保持する。
- 実体の `.pptx` は `data_dir/decks/<doc_id>/deck.pptx`、
  プレビュー PNG は `data_dir/previews/<doc_id>/slide_NNN.png` に管理する。
- 内部 LLM クライアントは持たず、アタッチ先の MCP ホスト AI と共同編集する。
"""

__version__ = "0.1.0"
