"""comp_sdk — Shared SDK for AI-human collaborative GUI MCP companion apps."""
from __future__ import annotations

from . import markdown_board
from ._app import App
from ._artifacts import ArtifactWatch, FileLook
from ._types import (
    CHAT_KINDS,
    REPLACE_ACTION,
    WILDCARD_KEY,
    DefinitionError,
    Doc,
    ExpertiseSpec,
    Op,
    OpFailure,
    ToolDefinitionError,
    ToolImage,
    ToolRefused,
    no_doc_message,
)

__version__ = "0.1.0"

__all__ = [
    "App",
    "ArtifactWatch",
    "CHAT_KINDS",
    "DefinitionError",
    "Doc",
    "ExpertiseSpec",
    "FileLook",
    "Op",
    "OpFailure",
    "REPLACE_ACTION",
    "ToolDefinitionError",
    "ToolImage",
    "ToolRefused",
    "WILDCARD_KEY",
    "__version__",
    "markdown_board",
    "no_doc_message",
]
