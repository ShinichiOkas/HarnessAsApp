"""添付の中身を文字にする部品。画面・盤・保存先を知らず、渡されたファイルだけを読む。

    r = await read_file(path, OcrConfig.from_settings(設定), ask_ai=AI が待ち受けているか)
    r.status == READ    r.text が読めた文字（Markdown）。`save_beside(path, r.text)` で隣に残す
    r.status == ASK_AI  r.png と AI_PROMPT を接続中の AI に渡し、返った文字を `from_ai(文字)` に通す。
                        AI が読めなければ `read_file(..., ask_ai=False)` で読み直す
    r.status == FAILED  r.reason が読めなかった理由
"""

from .letters import plain_letters
from .ocr_join import join_saved_ocr_text
from .reader import AI_PROMPT, OCR_ENGINES, OcrConfig, from_ai, is_image, read_file, save_beside
from .result import ASK_AI, FAILED, READ, Reading

__all__ = [
    "AI_PROMPT", "ASK_AI", "FAILED", "OCR_ENGINES", "READ", "OcrConfig", "Reading",
    "from_ai", "is_image", "join_saved_ocr_text", "plain_letters", "read_file", "save_beside",
]
