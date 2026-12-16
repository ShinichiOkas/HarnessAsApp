"""NDLOCR-Lite（国立国会図書館、CC BY 4.0）。縦書き・書籍・旧字向けで、利用者が外に置いた物だけを使う。

    git clone https://github.com/ndl-lab/ndlocr-lite.git   # モデル約 157 MB を含む
    設定 ocr_engine = "ndl"、ndlocr_dir = <置き場所>/src

動かすには opencv-python-headless・networkx・PyYAML なども要る（このアプリの依存には入れていない）。
モデルの読み込みに数秒かかるので、1 度だけ読み込んで使い回す。
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .result import Unreadable

logger = logging.getLogger(__name__)


def get_ndlocr_src_dir(ndlocr_dir: str | Path | None) -> Path | None:
    """`ocr.py` のあるフォルダー。1 つ上を指定されていても見つける。"""
    given = str(ndlocr_dir or "").strip()
    if not given:
        return None
    return next((c for c in (Path(given), Path(given) / "src") if (c / "ocr.py").is_file()), None)


def is_available(ndlocr_dir: str | Path | None) -> bool:
    src = get_ndlocr_src_dir(ndlocr_dir)
    return src is not None and any((src / "model").glob("*.onnx"))


def _model_args(src: Path) -> SimpleNamespace:
    """NDLOCR-Lite の `ocr.py` をコマンドで動かした時の既定値。"""
    model, config = src / "model", src / "config"
    return SimpleNamespace(
        det_weights=str(model / "deim-s-1024x1024.onnx"),
        det_classes=str(config / "ndl.yaml"),
        det_score_threshold=0.2,
        det_conf_threshold=0.25,
        det_iou_threshold=0.2,
        rec_weights=str(model / "parseq-ndl-24x768-100-tiny-153epoch-tegaki3-r8data-202604.onnx"),
        rec_weights30=str(model / "parseq-ndl-24x256-30-tiny-189epoch-tegaki3-r8data-202604.onnx"),
        rec_weights50=str(model / "parseq-ndl-24x384-50-tiny-300epoch-tegaki3-r8data-202604.onnx"),
        rec_classes=str(config / "NDLmoji.yaml"),
        device="cpu",
        enable_tcy=False,
    )


class NdlOcrEngine:
    """読み込み済みのモデル。"""

    def __init__(self, src: Path) -> None:
        if str(src) not in sys.path:  # ocr.py は自分のフォルダーを基準に import する
            sys.path.insert(0, str(src))
        import ocr  # type: ignore  # <置き場所>/ocr.py

        args = _model_args(src)
        logger.info("NDLOCR-Lite: loading models (%s)", src)
        self._ocr = ocr
        self._detector = ocr.get_detector(args)
        self._rec100 = ocr.get_recognizer(args=args)
        self._rec30 = ocr.get_recognizer(args=args, weights_path=args.rec_weights30)
        self._rec50 = ocr.get_recognizer(args=args, weights_path=args.rec_weights50)
        logger.info("NDLOCR-Lite: models loaded")

    def recognize_text(self, image_path: Path) -> str:
        import numpy as np
        from PIL import Image

        with Image.open(image_path) as im:
            img = np.array(im.convert("RGB"))
        result: dict[str, Any] = self._ocr._run_ocr_on_image_array(
            detector=self._detector,
            recognizer30=self._rec30,
            recognizer50=self._rec50,
            recognizer100=self._rec100,
            inputname=image_path.name,
            img=img,
            outputpath=".",  # save_viz=False なので書かれない
            save_viz=False,
        )
        return (result.get("text") or "").strip()


_engine: NdlOcrEngine | None = None
_engine_problem = ""  # 読み込みに失敗した理由。画像のたびに数秒かけて失敗し直さない
_engine_init_lock = threading.Lock()
_engine_run_lock = threading.Lock()  # onnxruntime のセッションを同時に使わない


def get_engine(ndlocr_dir: str | Path | None) -> NdlOcrEngine:
    """読み込み済みのモデルを返す。初回は数秒かかる。使えなければ `Unreadable`。"""
    global _engine, _engine_problem
    with _engine_init_lock:
        if _engine is not None:
            return _engine
        if not _engine_problem:
            src = get_ndlocr_src_dir(ndlocr_dir)
            if src is None:
                _engine_problem = "NDLOCR-Lite が見つかりません（設定 ndlocr_dir を確かめてください）"
                logger.warning("NDLOCR-Lite not found: ndlocr_dir=%r", ndlocr_dir)
            else:
                try:
                    _engine = NdlOcrEngine(src)
                    return _engine
                except Exception as exc:
                    logger.warning("NDLOCR-Lite failed to load", exc_info=True)
                    _engine_problem = f"NDLOCR-Lite を読み込めませんでした（{type(exc).__name__}: {exc}）"
        raise Unreadable(_engine_problem)


def reset_engine() -> None:
    """モデルと失敗の記憶を捨てる。設定 `ndlocr_dir` を変えたら呼ぶ。"""
    global _engine, _engine_problem
    with _engine_init_lock:
        _engine, _engine_problem = None, ""


def preload(ndlocr_dir: str | Path | None) -> bool:
    """先にモデルを読み込んでおく。数秒かかるので作業スレッドから呼ぶ。使えれば真。"""
    if not is_available(ndlocr_dir):
        return False
    try:
        get_engine(ndlocr_dir)
    except Unreadable:
        return False
    return True


def run_ocr(image_path: Path, ndlocr_dir: str | Path | None) -> str:
    """画像の文字を返す。重いので作業スレッドから呼ぶ。読めなければ `Unreadable`。"""
    engine = get_engine(ndlocr_dir)
    try:
        with _engine_run_lock:
            text = engine.recognize_text(image_path)
    except Exception as exc:
        logger.warning("NDLOCR-Lite failed: %s", image_path, exc_info=True)
        raise Unreadable(f"NDLOCR-Lite が失敗しました（{type(exc).__name__}: {exc}）") from exc
    if not text.strip():
        raise Unreadable("NDLOCR-Lite では文字が見つかりませんでした")
    return text
