"""comp_sdk — Shared SDK for AI-human collaborative GUI MCP companion apps."""
from __future__ import annotations

from . import markdown_board
from ._app import App
from ._types import (
    REPLACE_ACTION,
    WILDCARD_KEY,
    DefinitionError,
    OpFailure,
    ToolDefinitionError,
    ToolRefused,
)

__version__ = "0.1.0"

__all__ = [
    "App",
    "DefinitionError",
    "OpFailure",
    "REPLACE_ACTION",
    "ToolDefinitionError",
    "ToolRefused",
    "WILDCARD_KEY",
    "__version__",
    "markdown_board",
]
