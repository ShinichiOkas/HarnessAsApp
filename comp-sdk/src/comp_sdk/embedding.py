"""Turning text into vectors on this computer, so that a search can find what is meant in other words.

Needs the extra `comp-sdk[semantic]`; nothing here is imported or loaded until it is used.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from ._types import ToolRefused

__all__ = ["Embedder", "LocalEmbedder"]

logger = logging.getLogger(__name__)


class Embedder(Protocol):
    """`name` is recorded with the vectors; vectors of two names are never compared."""

    name: str

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """One vector per text, all of the same length. They need not be normalized."""
        ...


class LocalEmbedder:
    """The one model all apps share (384 dimensions, multilingual, no torch). It reads about the first 128 tokens.

    The model (about 250 MB) is looked for in `cache_dir`, by default where fastembed keeps its models.
    It is fetched from the network only with `download=True`.
    """

    name = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

    def __init__(self, cache_dir: Path | None = None, *, download: bool = False) -> None:
        self._cache_dir, self._download = cache_dir, download
        self._lock = threading.Lock()
        self._model: Any = None

    def embed(self, texts: Sequence[str]) -> list[Sequence[float]]:
        """Raises `ToolRefused`, with a sentence for people, when the library or the model is not there."""
        return list(self._load().embed(list(texts)))

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                try:
                    from fastembed import TextEmbedding
                except ImportError as exc:
                    raise ToolRefused("意味検索の部品（fastembed）が入っていません。install.bat を流してください。") from exc
                try:
                    self._model = TextEmbedding(
                        self.name,
                        cache_dir=None if self._cache_dir is None else str(self._cache_dir),
                        local_files_only=not self._download,
                    )
                except Exception as exc:  # noqa: BLE001 - fastembed raises many kinds
                    logger.warning("degraded: the embedding model could not be opened: %s", exc)
                    raise ToolRefused(f"意味検索のモデルを開けませんでした（{exc}）。") from exc
            return self._model
