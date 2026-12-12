"""comp-sheet: Excel の表を 1 行ずつ AI で処理・編集・集計するコンパニオン。

- 読みは自前（zip の XML を直に読む＋openpyxl）。書き戻しは対象のシートの XML の対象セルだけを書き換える。
- 共通基盤は `comp_sdk` を使用する。
"""

__version__ = "0.1.0"
