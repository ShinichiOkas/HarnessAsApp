"""Rotating JSONL logging (`{log_dir}/app.jsonl` + `sys.stderr`).

Strictly guarantees zero bytes written to `sys.stdout` so stdio MCP JSON-RPC
streams are never corrupted.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import sys
from datetime import datetime, timezone
from pathlib import Path

LOG_FILE = "app.jsonl"
MAX_BYTES = 1_000_000
BACKUPS = 3
_MARK = "_comp_sdk_handler"
_MCP_ROOT_MARK = "_comp_sdk_mcp_root_handler"

_STANDARD_ATTRS = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "funcName",
        "lineno",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "exc_info",
        "exc_text",
        "stack_info",
        "message",
        "asctime",
        "taskName",
    }
)

_QUIET_LOGGERS = ("httpx", "httpcore", "uvicorn.access")


class JsonlFormatter(logging.Formatter):
    """Formats each log record as a single-line JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        obj: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "func": record.funcName,
            "line": record.lineno,
        }
        if record.exc_info:
            obj["exc_info"] = self.formatException(record.exc_info)
        if record.stack_info:
            obj["stack"] = record.stack_info
        for k, v in record.__dict__.items():
            if k in _STANDARD_ATTRS:
                continue
            try:
                json.dumps(v)
                obj[k] = v
            except (TypeError, ValueError):
                obj[k] = str(v)
        return json.dumps(obj, ensure_ascii=False)


def _is_tty(stream: object) -> bool:
    try:
        return bool(stream.isatty())  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return False


def _echo_stderr(line: str) -> None:
    """Write a JSONL log line exclusively to `sys.stderr` (never `sys.stdout`)."""
    stream = sys.stderr
    if stream is None:
        return
    enc = (getattr(stream, "encoding", None) or "utf-8") if _is_tty(stream) else "utf-8"
    data = (line + "\n").encode(enc, errors="backslashreplace")
    buf = getattr(stream, "buffer", None)
    if buf is not None:
        buf.write(data)
        buf.flush()
    else:
        stream.write(data.decode(enc, errors="replace"))
        stream.flush()


def _utf8_stderr_if_redirected() -> None:
    """Force UTF-8 with `backslashreplace` when stderr is a pipe or file."""
    stream = sys.stderr
    if stream is None or _is_tty(stream):
        return
    enc = (getattr(stream, "encoding", None) or "").lower().replace("_", "-")
    if enc in ("utf-8", "utf8"):
        return
    try:
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass


def _quiet_third_party_loggers() -> None:
    for name in _QUIET_LOGGERS:
        lg = logging.getLogger(name)
        if lg.level < logging.WARNING:
            lg.setLevel(logging.WARNING)


class _AppHandler(logging.Handler):
    """Dual handler writing to rotating `app.jsonl` and `sys.stderr`."""

    def __init__(self, log_dir: Path) -> None:
        super().__init__()
        self.problem: str | None = None
        self._file: logging.handlers.RotatingFileHandler | None = None
        try:
            Path(log_dir).mkdir(parents=True, exist_ok=True)
            self._file = logging.handlers.RotatingFileHandler(
                Path(log_dir) / LOG_FILE,
                maxBytes=MAX_BYTES,
                backupCount=BACKUPS,
                encoding="utf-8",
            )
        except OSError as exc:
            self.problem = f"cannot open log file in {log_dir}: {exc}"

    def setFormatter(self, fmt: logging.Formatter | None) -> None:  # noqa: N802
        super().setFormatter(fmt)
        if self._file is not None:
            self._file.setFormatter(fmt)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if self._file is not None:
                self._file.emit(record)
            _echo_stderr(self.format(record))
        except Exception:  # noqa: BLE001
            self.handleError(record)

    def flush(self) -> None:
        if self._file is not None:
            self._file.flush()

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
        super().close()


def mark_root_handlers_added_since(before: list[logging.Handler]) -> int:
    """Tag root handlers implicitly installed by `MCPServer()` initialization."""
    n = 0
    for h in logging.getLogger().handlers:
        if not any(h is b for b in before):
            setattr(h, _MCP_ROOT_MARK, True)
            n += 1
    return n


def drop_mcp_root_handlers() -> int:
    """Remove `RichHandler` or tagged handlers added to the root logger by MCP SDK."""
    root = logging.getLogger()
    dropped = [
        h
        for h in list(root.handlers)
        if type(h).__name__ == "RichHandler"
        or getattr(h, _MCP_ROOT_MARK, False)
        or getattr(h, "stream", None) is sys.stdout
    ]
    for h in dropped:
        root.removeHandler(h)
    return len(dropped)


def setup(app_id: str, log_dir: Path, package: str = "") -> list[str]:
    """Attach the JSONL+stderr handler to the `comp_sdk`, `comp.<app_id>` and app package loggers.

    `package` is the app's import package (`comp_<name>_app`), so every `logging.getLogger(__name__)`
    below it reaches the same file.
    """
    drop_mcp_root_handlers()
    _utf8_stderr_if_redirected()
    _quiet_third_party_loggers()

    h = _AppHandler(Path(log_dir))
    h.setFormatter(JsonlFormatter())
    setattr(h, _MARK, True)

    old: set[logging.Handler] = set()
    for name in dict.fromkeys(("comp_sdk", f"comp.{app_id}", package.split(".")[0] or "comp_sdk")):
        lg = logging.getLogger(name)
        lg.setLevel(logging.INFO)
        lg.propagate = False
        for o in list(lg.handlers):
            if getattr(o, _MARK, False):
                lg.removeHandler(o)
                old.add(o)
        lg.addHandler(h)
    for o in old:
        o.close()
    return [h.problem] if h.problem else []


def flush_all() -> None:
    for name in list(logging.Logger.manager.loggerDict):
        lg = logging.getLogger(name)
        for h in lg.handlers:
            if getattr(h, _MARK, False):
                try:
                    h.flush()
                except Exception:  # noqa: BLE001
                    pass
