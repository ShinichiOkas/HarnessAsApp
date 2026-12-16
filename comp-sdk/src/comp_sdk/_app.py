"""Core `App` runtime: stdio MCP server, loopback GUI HTTP server, CSRF protection, and Single-Owner IPC."""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import inspect
import json
import logging
import os
import secrets
import socket
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import MappingProxyType
from typing import Any, get_args, get_type_hints
from urllib.parse import urlsplit

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from ._artifacts import ArtifactWatch
from ._instance import InstanceInfo, InstanceLock, home_key
from ._kit import default_kit
from ._logjson import drop_mcp_root_handlers, flush_all, mark_root_handlers_added_since, setup as setup_logging
from ._manifest import Manifest, find_root, load_manifest
from ._serve import DataMounts
from ._types import (
    APP_TOOLS_MAX_WITH_WHITEBOARD,
    CSRF_HEADER,
    MAX_TOOLS,
    SCRIBE_PROTOCOL,
    Caller,
    DefinitionError,
    ExpertiseSpec,
    ToolDefinitionError,
    ToolImage,
    ToolRefused,
    WhiteboardSpec,
)
from ._whiteboard import ToolDef, Whiteboard, human_tool_defs, tool_defs
from ._window import UI_MODES, WindowConfig, WindowProcess


def _import_mcp_server() -> Any:
    try:
        from mcp.server.mcpserver import MCPServer

        return MCPServer
    except ImportError:
        from mcp.server.fastmcp import FastMCP

        return FastMCP


@dataclass
class _RegisteredTool:
    name: str
    description: str
    fn: Callable[..., Any]
    human_only: bool = False
    accepts_caller: bool = False


def _to_mcp(result: Any) -> Any:
    """A `ToolImage` as the content blocks of an MCP result: its `info` as text, then the picture."""
    if not isinstance(result, ToolImage):
        return result
    try:
        from mcp.server.mcpserver import Image
    except ImportError:
        from mcp.server.fastmcp import Image
    info = json.dumps({**result.info, "mime": result.mime}, ensure_ascii=False)
    return [info, Image(data=result.data, format=result.mime.removeprefix("image/"))]


def _may_return_image(fn: Callable[..., Any]) -> bool:
    try:
        returns = get_type_hints(fn).get("return")
    except (NameError, TypeError):
        return False
    return returns is ToolImage or ToolImage in get_args(returns)


def _fn_accepts_caller(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return "caller" in sig.parameters


def _make_mcp_wrapper(tool: _RegisteredTool, invoker: Callable[[str, dict[str, Any]], Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Build an async wrapper whose signature mirrors `tool.fn` minus `caller` for MCP schema generation."""
    sig = inspect.signature(tool.fn)
    params = [p for name, p in sig.parameters.items() if name != "caller"]
    new_sig = sig.replace(parameters=params)

    async def _wrapper(*args: Any, **kwargs: Any) -> Any:
        bound = new_sig.bind(*args, **kwargs)
        bound.apply_defaults()
        return _to_mcp(await invoker(tool.name, dict(bound.arguments)))

    _wrapper.__name__ = tool.name
    _wrapper.__doc__ = tool.description or (tool.fn.__doc__ or "")
    _wrapper.__signature__ = new_sig  # type: ignore[attr-defined]
    ann = {k: v for k, v in getattr(tool.fn, "__annotations__", {}).items() if k != "caller"}
    _wrapper.__annotations__ = ann
    return _wrapper


def _bind_loopback_socket() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    sock.setblocking(False)
    port = int(sock.getsockname()[1])
    return sock, port


def _infer_caller_root() -> Path:
    this_dir = Path(__file__).resolve().parent
    for frame_info in inspect.stack()[2:]:
        fname = frame_info.filename
        if not fname or fname.startswith("<"):
            continue
        p = Path(fname).resolve()
        if this_dir not in p.parents and p != this_dir:
            try:
                return find_root(p)
            except Exception:  # noqa: BLE001
                continue
    return find_root(Path.cwd())


def _safe_static_resolve(base: Path, rel: str) -> Path | None:
    if "\x00" in rel:
        return None
    norm = rel.replace("\\", "/").lstrip("/")
    if not norm:
        norm = "index.html"
    if PureWindowsPath(norm).drive or PureWindowsPath(norm).root:
        return None
    parts = PurePosixPath(norm).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        return None
    target = (base / PurePosixPath(*parts)).resolve()
    base_res = base.resolve()
    rp = os.path.normcase(os.path.realpath(str(target)))
    rb = os.path.normcase(os.path.realpath(str(base_res))).rstrip("\\/")
    if not (rp == rb or rp.startswith(rb + os.sep)):
        return None
    if target.is_dir():
        idx = target / "index.html"
        return idx if idx.is_file() else None
    return target if target.is_file() else None


class _UvicornHandle:
    """Runs a Starlette ASGI app on a pre-bound loopback socket in the current event loop."""

    def __init__(self, asgi_app: Any, sock: socket.socket, port: int) -> None:
        self.sock = sock
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        config = uvicorn.Config(
            asgi_app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
            lifespan="off",
        )
        self._server = uvicorn.Server(config)
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._server.serve(sockets=[self.sock]))
        for _ in range(200):
            if self._server.started:
                return
            if self._task.done():
                exc = self._task.exception()
                if exc is not None:
                    raise exc
                return
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        self._server.should_exit = True
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(self._task, timeout=3.0)
        with contextlib.suppress(OSError):
            self.sock.close()


class App:
    """Main entry point for a `comp-sdk` companion application."""

    def __init__(self, root: str | os.PathLike[str] | None = None, *, environ: Mapping[str, str] | None = None) -> None:
        resolved_root = find_root(Path(root)) if root is not None else _infer_caller_root()
        self.manifest: Manifest = load_manifest(resolved_root)
        default_kit().validate_groups(self.manifest.ui_kit)

        self.id: str = self.manifest.id
        self.root: Path = self.manifest.root
        self.logger: logging.Logger = logging.getLogger(f"comp.{self.id}")
        self.artifacts = ArtifactWatch(self.logger)
        self._environ: dict[str, str] = dict(os.environ) if environ is None else dict(environ)

        data_override = (self._environ.get("COMP_APP_DATA_DIR") or "").strip()
        if data_override:
            self.data_dir: Path = Path(data_override).resolve()
            self.log_dir: Path = self.data_dir / "_logs"
            self.run_dir: Path = self.data_dir / "_run"
        else:
            home_raw = (self._environ.get("COMP_APP_HOME") or "").strip()
            base = Path(home_raw).resolve() if home_raw else (Path.home() / ".comp-apps").resolve()
            app_home = base / self.id
            self.data_dir = app_home / "data"
            self.log_dir = app_home / "logs"
            self.run_dir = app_home / "run"

        ws_env = (self._environ.get("COMP_APP_WORKSPACE") or "").strip()
        self.workspace_dir: Path | None = Path(ws_env).resolve() if ws_env else None
        self._ui_mode: str = (self._environ.get("COMP_APP_UI") or "auto").strip().lower() or "auto"

        self._static_dir: Path | None = None
        self._open_on_start: bool = False
        self._data_mounts = DataMounts()
        self._expertise: ExpertiseSpec | None = None
        self._wb: Whiteboard | None = None
        self._app_tools: dict[str, _RegisteredTool] = {}
        self._wb_tools: dict[str, _RegisteredTool] = {}
        self._human_tools: dict[str, _RegisteredTool] = {}
        self._on_start_hooks: list[Callable[[], Any]] = []
        self._on_stop_hooks: list[Callable[[], Any]] = []
        self._on_first_use_hooks: list[Callable[[], Any]] = []
        self._first_doc: str = ""
        self._started = False
        self._first_use: asyncio.Task[None] | None = None

        self._csrf_token: str = secrets.token_urlsafe(32)
        self._gui_server: _UvicornHandle | None = None
        self._ipc_server: _UvicornHandle | None = None
        self._window: WindowProcess | None = None
        self._gui_url: str | None = None

    @property
    def board(self) -> Any:
        return self._wb.board if self._wb is not None else None

    @property
    def home(self) -> Any:
        return self._wb.home if self._wb is not None else None

    @property
    def materials(self) -> Any:
        return self._wb.materials if self._wb is not None else None

    @property
    def whiteboard_instance(self) -> Whiteboard | None:
        return self._wb

    @property
    def ui_mode(self) -> str:
        """How the GUI is shown: `auto`, `window`, `browser` or `headless` (`--ui` wins over `COMP_APP_UI`)."""
        return self._ui_mode

    @property
    def environ(self) -> Mapping[str, str]:
        """Read-only environment this app was built with (`build_app(environ=)`, else `os.environ`)."""
        return MappingProxyType(self._environ)

    @property
    def csrf_token(self) -> str:
        return self._csrf_token

    @property
    def gui_url(self) -> str | None:
        return self._gui_url

    def bundled_path(self, rel: str | os.PathLike[str]) -> Path:
        raw = os.fspath(rel)
        if not raw or "\x00" in raw or Path(raw).is_absolute():
            raise DefinitionError(f"bundled_path requires a relative path: {rel!r}")
        parts = PurePosixPath(raw.replace("\\", "/")).parts
        if ".." in parts:
            raise DefinitionError(f"bundled_path must not contain '..': {rel!r}")
        target = (self.root / Path(raw)).resolve()
        rp = os.path.normcase(os.path.realpath(str(target)))
        rb = os.path.normcase(os.path.realpath(str(self.root))).rstrip("\\/")
        if not (rp == rb or rp.startswith(rb + os.sep)):
            raise DefinitionError(f"bundled_path escapes app root: {rel!r}")
        return target

    # ------------------------------------------------------------------
    # Configuration & Registration API
    # ------------------------------------------------------------------
    def gui(self, static_dir: str | os.PathLike[str], *, open_on_start: bool = False) -> None:
        p = Path(static_dir)
        self._static_dir = p.resolve() if p.is_absolute() else self.bundled_path(static_dir)
        self._open_on_start = bool(open_on_start)

    def serve_data(self, name: str, rel: str | os.PathLike[str]) -> None:
        p = Path(rel)
        target = p.resolve() if p.is_absolute() else self.bundled_path(rel)
        self._data_mounts.mount(name, target)

    def data_url(self, name: str, rel: str, *, version: object = None) -> str:
        """URL of the file `rel` inside the folder registered with `serve_data(name, ...)`."""
        return self._data_mounts.url(name, rel, version)

    def expertise(
        self,
        *,
        name: str = "専門家",
        system: str = "",
        ops_doc: str = "",
        knowledge_dir: str | None = None,
    ) -> ExpertiseSpec:
        spec = ExpertiseSpec(name=name, system=system, ops_doc=ops_doc, knowledge_dir=knowledge_dir)
        self._expertise = spec
        if self._wb is not None:
            self._wb.expertise = spec
            if spec.knowledge_dir:
                self._wb.materials._expertise_src = (self.root / spec.knowledge_dir) / "reference"
        return spec

    def whiteboard(
        self,
        *,
        format: str,  # noqa: A002
        suffix: str,
        empty: Any,
        apply: Any,
        first_doc: str = "",
        **kwargs: Any,
    ) -> Whiteboard:
        """Define the board. With `first_doc`, an empty home gets a document of that name on first use."""
        if self._wb is not None:
            raise DefinitionError("app.whiteboard(...) may only be called once")
        spec = WhiteboardSpec(format=format, suffix=suffix, empty=empty, apply=apply, **kwargs)
        wb = Whiteboard(self, spec, expertise=self._expertise)
        self._wb = wb
        self._first_doc = first_doc.strip()
        prefix = self.manifest.tool_prefix
        self._wb_tools.clear()
        for td in tool_defs(wb, prefix):
            self._wb_tools[td.name] = _RegisteredTool(
                name=td.name,
                description=td.description,
                fn=td.fn,
                human_only=False,
                accepts_caller=_fn_accepts_caller(td.fn),
            )
        for td in human_tool_defs(wb, prefix):
            self._human_tools[td.name] = _RegisteredTool(
                name=td.name,
                description=td.description,
                fn=td.fn,
                human_only=True,
                accepts_caller=_fn_accepts_caller(td.fn),
            )
        self._check_tool_budget()
        return wb

    def _check_tool_budget(self) -> None:
        total = len(self._wb_tools) + len(self._app_tools)
        if total > MAX_TOOLS:
            limit = APP_TOOLS_MAX_WITH_WHITEBOARD if self._wb is not None else MAX_TOOLS
            raise ToolDefinitionError(
                f"too many MCP tools ({total} > {MAX_TOOLS}); at most {limit} app-specific tools allowed"
            )

    def tool(
        self,
        fn: Callable[..., Any] | None = None,
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> Any:
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            tname = (name or func.__name__).strip()
            if not tname:
                raise ToolDefinitionError("tool name must be non-empty")
            if tname in self._app_tools or tname in self._wb_tools or tname in self._human_tools:
                raise ToolDefinitionError(f"duplicate tool name: {tname!r}")
            self._app_tools[tname] = _RegisteredTool(
                name=tname,
                description=(description if description is not None else (func.__doc__ or "")).strip(),
                fn=func,
                human_only=False,
                accepts_caller=_fn_accepts_caller(func),
            )
            self._check_tool_budget()
            return func

        return decorator(fn) if fn is not None else decorator

    def human_tool(
        self,
        fn: Callable[..., Any] | None = None,
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> Any:
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            tname = (name or func.__name__).strip()
            if not tname:
                raise ToolDefinitionError("human_tool name must be non-empty")
            if tname in self._app_tools or tname in self._wb_tools or tname in self._human_tools:
                raise ToolDefinitionError(f"duplicate tool name: {tname!r}")
            self._human_tools[tname] = _RegisteredTool(
                name=tname,
                description=(description if description is not None else (func.__doc__ or "")).strip(),
                fn=func,
                human_only=True,
                accepts_caller=_fn_accepts_caller(func),
            )
            return func

        return decorator(fn) if fn is not None else decorator

    def on_start(self, fn: Callable[[], Any]) -> Callable[[], Any]:
        self._on_start_hooks.append(fn)
        return fn

    def on_first_use(self, fn: Callable[[], Any]) -> Callable[[], Any]:
        """Run `fn` once, when a person or the AI first uses the app and the first document is settled.

        Starting the process is not a use. `app.board.snapshot()` is None if the home already holds
        documents and none has been opened yet.
        """
        self._on_first_use_hooks.append(fn)
        return fn

    def on_stop(self, fn: Callable[[], Any]) -> Callable[[], Any]:
        self._on_stop_hooks.append(fn)
        return fn

    def _all_mcp_tools(self) -> dict[str, _RegisteredTool]:
        return {**self._wb_tools, **self._app_tools}

    def _all_gui_tools(self) -> dict[str, _RegisteredTool]:
        return {**self._wb_tools, **self._app_tools, **self._human_tools}

    def _guide_text(self) -> str:
        if self._wb is not None:
            return self._wb.full_guide_markdown()
        parts = [f"# {self.manifest.label}"]
        if self.manifest.summary:
            parts.append(self.manifest.summary)
        if self._expertise is not None:
            parts.extend(self._expertise.guide_sections(self.root))
        return "\n\n".join(parts)

    def _first_use_timing(self, name: str, arguments: dict[str, Any], caller: Caller) -> str:
        """When this call counts as the first use: `before` it runs, `after` it (it opens a document), or not (``)."""
        if name != f"{self.manifest.tool_prefix}_docs" or name not in self._wb_tools:
            return "before"
        action = arguments.get("action", "list")
        if action in ("open", "new", "import"):
            return "after"
        return "before" if caller == "human" or action == "open_ui" else ""

    async def _settle_first_use(self) -> None:
        if not self._started:
            return
        if self._first_use is None:
            self._first_use = asyncio.create_task(self._run_first_use())
        if asyncio.current_task() is not self._first_use:
            await asyncio.shield(self._first_use)  # concurrent callers wait for the same document

    async def _run_first_use(self) -> None:
        if self._wb is not None and self._first_doc:
            try:
                await self._wb.home.ensure_first_doc(self._first_doc)
            except Exception:  # noqa: BLE001
                self.logger.exception("cannot create the first document")
        for hook in self._on_first_use_hooks:
            try:
                res = hook()
                if inspect.isawaitable(res):
                    await res
            except Exception:  # noqa: BLE001
                self.logger.exception("on_first_use hook failed")

    async def _invoke_tool(self, name: str, arguments: dict[str, Any], *, caller: Caller) -> Any:
        tools = self._all_gui_tools() if caller == "human" else self._all_mcp_tools()
        reg = tools.get(name)
        if reg is None:
            raise KeyError(f"unknown tool: {name}")
        kwargs = dict(arguments or {})
        kwargs.pop("caller", None)
        if reg.accepts_caller:
            kwargs["caller"] = caller
        timing = self._first_use_timing(name, kwargs, caller)
        if timing == "before":
            await self._settle_first_use()
        try:
            res = reg.fn(**kwargs)
            if inspect.isawaitable(res):
                res = await res
            if timing == "after" and self.board.snapshot() is not None:
                await self._settle_first_use()
            return res
        except ToolRefused as exc:
            return {"ok": False, "code": "refused", "message": str(exc)}

    # ------------------------------------------------------------------
    # GUI HTTP Server (Starlette)
    # ------------------------------------------------------------------
    def _app_info_payload(self) -> dict[str, Any]:
        m = self.manifest
        layout = m.ui_scribe_layout or "canvas"
        return {
            "id": m.id,
            "label": m.label,
            "version": m.version,
            "icon": m.icon,
            "summary": m.summary,
            "tool_prefix": m.tool_prefix,
            "csrf_token": self._csrf_token,
            "tools": list(self._all_gui_tools().keys()),
            "ui": m.ui,
            "scribe": {
                "protocol": default_kit().scribe_protocol if "scribe" in m.ui_kit else SCRIBE_PROTOCOL,
                "layout": layout,
                "panels": m.ui_scribe_panels,
                "prefix": m.tool_prefix,
            },
            "agent_label": self._expertise.name if self._expertise is not None else "AI",
        }

    def create_gui_asgi(self) -> Starlette:
        kit = default_kit()
        manifest = self.manifest

        async def health(_request: Request) -> Response:
            return JSONResponse({"ok": True, "id": self.id, "version": manifest.version})

        async def app_json(_request: Request) -> Response:
            return JSONResponse(self._app_info_payload(), headers={"Cache-Control": "no-store"})

        async def kit_file(request: Request) -> Response:
            rel = str(request.path_params.get("path", ""))
            resolved = kit.resolve(rel, groups=manifest.ui_kit)
            if resolved is None:
                return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
            return FileResponse(resolved)

        async def data_file(request: Request) -> Response:
            name = str(request.path_params.get("name", ""))
            rel = str(request.path_params.get("path", ""))
            resolved = self._data_mounts.resolve(name, rel)
            if resolved is None:
                return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
            return FileResponse(resolved)

        async def api_tool(request: Request) -> Response:
            token = request.headers.get(CSRF_HEADER, "")
            if not token or not secrets.compare_digest(token, self._csrf_token):
                return JSONResponse({"ok": False, "error": "invalid or missing CSRF token"}, status_code=403)
            origin = request.headers.get("origin")
            if origin:
                parsed = urlsplit(origin)
                host_hdr = request.headers.get("host", "")
                if parsed.scheme != "http" or parsed.netloc != host_hdr:
                    return JSONResponse({"ok": False, "error": "cross-origin request refused"}, status_code=403)
            name = str(request.path_params.get("name", ""))
            if name not in self._all_gui_tools():
                return JSONResponse({"ok": False, "error": f"unknown tool: {name}"}, status_code=404)
            try:
                raw = await request.body()
                body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except (UnicodeDecodeError, ValueError):
                return JSONResponse({"ok": False, "error": "invalid JSON body"}, status_code=400)
            if not isinstance(body, dict):
                return JSONResponse({"ok": False, "error": "request body must be a JSON object"}, status_code=400)
            try:
                result = await self._invoke_tool(name, body, caller="human")
            except TypeError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            except Exception as exc:  # noqa: BLE001
                self.logger.exception("gui tool %s failed", name)
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
            return JSONResponse({"ok": True, "result": result.to_json() if isinstance(result, ToolImage) else result})

        async def static_serve(request: Request) -> Response:
            if self._static_dir is None:
                return JSONResponse({"ok": False, "error": "GUI static_dir is not configured"}, status_code=404)
            rel = str(request.path_params.get("path", ""))
            target = _safe_static_resolve(self._static_dir, rel)
            if target is None:
                return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
            if target.suffix.lower() in (".html", ".htm"):
                raw_html = target.read_text(encoding="utf-8-sig")
                injected = kit.inject(raw_html, manifest.ui_kit, csrf_token=self._csrf_token)
                return HTMLResponse(injected, headers={"Cache-Control": "no-store"})
            return FileResponse(target)

        routes = [
            Route("/_sdk/health", health, methods=["GET"]),
            Route("/_sdk/app.json", app_json, methods=["GET"]),
            Route("/_sdk/kit/{path:path}", kit_file, methods=["GET"]),
            Route("/_sdk/data/{name}/{path:path}", data_file, methods=["GET"]),
            Route("/api/tools/{name}", api_tool, methods=["POST"]),
            Route("/", static_serve, methods=["GET"]),
            Route("/{path:path}", static_serve, methods=["GET"]),
        ]
        return Starlette(routes=routes)

    # ------------------------------------------------------------------
    # Internal IPC Server (Single-Owner Multiplexing)
    # ------------------------------------------------------------------
    def _create_ipc_asgi(self, ipc_token: str) -> Starlette:
        def _authed(request: Request) -> bool:
            auth = request.headers.get("authorization", "")
            if not auth.startswith("Bearer "):
                return False
            return secrets.compare_digest(auth[7:], ipc_token)

        async def ipc_health(request: Request) -> Response:
            if not _authed(request):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            return JSONResponse({"ok": True, "pid": os.getpid(), "id": self.id})

        async def ipc_show(request: Request) -> Response:
            if not _authed(request):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            await self.ensure_ui()
            return JSONResponse({"ok": True, "gui_url": self._gui_url})

        async def ipc_tools_list(request: Request) -> Response:
            if not _authed(request):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            return JSONResponse({"ok": True, "tools": list(self._all_mcp_tools().keys())})

        async def ipc_tools_call(request: Request) -> Response:
            if not _authed(request):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            try:
                body = await request.json()
            except Exception:  # noqa: BLE001
                return JSONResponse({"ok": False, "error": "invalid JSON"}, status_code=400)
            name = str(body.get("name", ""))
            args = body.get("arguments") or {}
            if not isinstance(args, dict):
                return JSONResponse({"ok": False, "error": "arguments must be a dict"}, status_code=400)
            try:
                res = await self._invoke_tool(name, args, caller="agent")
            except KeyError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
            except Exception as exc:  # noqa: BLE001
                self.logger.exception("ipc tool %s failed", name)
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
            if isinstance(res, ToolImage):
                image = {"mime": res.mime, "data": base64.b64encode(res.data).decode("ascii")}
                return JSONResponse({"ok": True, "result": dict(res.info), "image": image})
            return JSONResponse({"ok": True, "result": res})

        async def ipc_guide(request: Request) -> Response:
            if not _authed(request):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            return JSONResponse({"ok": True, "guide": self._guide_text()})

        return Starlette(
            routes=[
                Route("/_ipc/health", ipc_health, methods=["GET"]),
                Route("/_ipc/show", ipc_show, methods=["POST"]),
                Route("/_ipc/tools/list", ipc_tools_list, methods=["GET"]),
                Route("/_ipc/tools/call", ipc_tools_call, methods=["POST"]),
                Route("/_ipc/guide", ipc_guide, methods=["GET"]),
            ]
        )

    # ------------------------------------------------------------------
    # Window management & agent notification
    # ------------------------------------------------------------------
    async def notify_agent(
        self,
        message: str,
        *,
        speaker: str = "system",
        wake_listener: bool = True,
    ) -> dict[str, Any]:
        """Append an app event to chat and wake any active `<prefix>_listen` caller."""
        if self._wb is None:
            return {"ok": False, "code": "no_whiteboard", "listening": False}
        return await self._wb.enqueue_request(message, speaker=speaker, wake_listener=wake_listener)

    async def ensure_ui(self) -> bool:
        if self._static_dir is None or self._gui_url is None:
            return False
        if self._ui_mode == "headless":
            return False
        if self._window is None:
            m = self.manifest
            state_path = self.run_dir / "window.json"
            cfg = WindowConfig(
                url=self._gui_url,
                health_url=f"{self._gui_url.rstrip('/')}/_sdk/health",
                title=m.label,
                icon=m.icon,
                state_path=state_path,
                width=m.window_width,
                height=m.window_height,
                frameless=m.window_frameless,
                transparent=m.window_transparent,
                background=m.window_background,
                on_top=m.window_on_top,
                min_size=m.window_min_size,
                drag_region=m.window_drag_region,
                ui_mode=self._ui_mode,
            )
            self._window = WindowProcess(cfg, logger=self.logger)
        return self._window.show()

    # ------------------------------------------------------------------
    # MCP server builder
    # ------------------------------------------------------------------
    def _build_mcp_server(
        self,
        invoker: Callable[[str, dict[str, Any]], Awaitable[Any]],
        guide_loader: Callable[[], Awaitable[str]],
    ) -> Any:
        mcp_cls = _import_mcp_server()
        before = list(logging.getLogger().handlers)
        instructions = self.manifest.summary or f"{self.manifest.label} companion app"
        server = mcp_cls(name=self.id, instructions=instructions)
        mark_root_handlers_added_since(before)
        drop_mcp_root_handlers()

        for tool in self._all_mcp_tools().values():
            wrapper = _make_mcp_wrapper(tool, invoker)
            # Hosts show the structured result instead of the content blocks, so a picture must not have one.
            structured = False if _may_return_image(tool.fn) else None
            server.add_tool(wrapper, name=tool.name, description=tool.description, structured_output=structured)

        guide_uri = f"comp://{self.id}/guide"

        @server.resource(
            guide_uri,
            name=f"{self.id}_guide",
            description=f"{self.manifest.label} の操作ガイドと専門知識",
            mime_type="text/markdown",
        )
        async def _guide_resource() -> str:
            return await guide_loader()

        return server

    # ------------------------------------------------------------------
    # Lifecycle & CLI Entry Point
    # ------------------------------------------------------------------
    def _home_folder_for_lock(self) -> Path:
        if self.workspace_dir is not None:
            return self.workspace_dir
        if self._wb is not None:
            return Path(self.data_dir) / self._wb.spec.scratchpad
        return self.data_dir

    def _parse_cli(self, argv: list[str] | None) -> argparse.Namespace:
        p = argparse.ArgumentParser(prog=self.id, description=self.manifest.summary or self.manifest.label)
        p.add_argument("--workspace", type=Path, default=None, help="Workspace folder to collaborate in")
        p.add_argument("--scratchpad", action="store_true", help="Force scratchpad home (ignore workspace)")
        p.add_argument("--ui", choices=UI_MODES, default=None, help="UI mode: auto, window, browser, headless")
        p.add_argument("--standalone", action="store_true", help="Run GUI standalone without stdio MCP")
        p.add_argument("--open-on-start", action="store_true", help="Open GUI window immediately on startup")
        return p.parse_args(argv)

    def run(self, argv: list[str] | None = None) -> None:
        args = self._parse_cli(argv)
        if args.scratchpad:
            self.workspace_dir = None
        elif args.workspace is not None:
            self.workspace_dir = Path(args.workspace).resolve()
        if args.ui is not None:
            self._ui_mode = args.ui
        if args.open_on_start:
            self._open_on_start = True

        setup_logging(self.id, self.log_dir, self.manifest.entry)
        try:
            asyncio.run(self._run_async(standalone=bool(args.standalone)))
        except KeyboardInterrupt:
            pass
        finally:
            flush_all()

    async def _run_async(self, *, standalone: bool) -> None:
        lock_dir = self.run_dir / home_key(self._home_folder_for_lock())
        lock = InstanceLock(lock_dir)
        if lock.acquire():
            await self._run_owner(lock, standalone=standalone)
        else:
            await self._run_secondary(lock, standalone=standalone)

    async def _run_owner(self, lock: InstanceLock, *, standalone: bool) -> None:
        try:
            if self._static_dir is not None:
                gui_sock, gui_port = _bind_loopback_socket()
                self._gui_server = _UvicornHandle(self.create_gui_asgi(), gui_sock, gui_port)
                await self._gui_server.start()
                self._gui_url = f"{self._gui_server.url}/"
                self.logger.info("gui server listening on %s", self._gui_url)

            ipc_token = secrets.token_urlsafe(32)
            ipc_sock, ipc_port = _bind_loopback_socket()
            self._ipc_server = _UvicornHandle(self._create_ipc_asgi(ipc_token), ipc_sock, ipc_port)
            await self._ipc_server.start()
            lock.write_info(
                InstanceInfo(
                    pid=os.getpid(),
                    ipc_url=self._ipc_server.url,
                    ipc_token=ipc_token,
                    gui_url=self._gui_url or "",
                )
            )
            self.logger.info("ipc server listening on %s (owner pid=%d)", self._ipc_server.url, os.getpid())

            if self._wb is not None:
                await self._wb.start()
            for hook in self._on_start_hooks:
                res = hook()
                if inspect.isawaitable(res):
                    await res
            self._started = True

            if standalone or self._open_on_start:
                await self.ensure_ui()

            if standalone:
                if self._window is not None and self._window.is_running:
                    await self._window.wait()
                else:
                    stop_ev = asyncio.Event()
                    await stop_ev.wait()
            else:
                async def _local_invoke(name: str, arguments: dict[str, Any]) -> Any:
                    return await self._invoke_tool(name, arguments, caller="agent")

                async def _local_guide() -> str:
                    return self._guide_text()

                server = self._build_mcp_server(_local_invoke, _local_guide)
                await server.run_stdio_async()
        finally:
            self._started = False
            if self._first_use is not None:
                await asyncio.wait([self._first_use], timeout=10.0)
            for hook in reversed(self._on_stop_hooks):
                with contextlib.suppress(Exception):
                    res = hook()
                    if inspect.isawaitable(res):
                        await res
            if self._wb is not None:
                with contextlib.suppress(Exception):
                    await self._wb.stop()
            if self._window is not None:
                with contextlib.suppress(Exception):
                    self._window.stop()
            if self._ipc_server is not None:
                with contextlib.suppress(Exception):
                    await self._ipc_server.stop()
            if self._gui_server is not None:
                with contextlib.suppress(Exception):
                    await self._gui_server.stop()
            lock.release()

    async def _wait_for_owner_info(self, lock: InstanceLock, timeout: float = 5.0) -> InstanceInfo | None:
        deadline = asyncio.get_running_loop().time() + timeout
        async with httpx.AsyncClient(timeout=2.0) as client:
            while asyncio.get_running_loop().time() < deadline:
                info = lock.read_info()
                if info is not None:
                    try:
                        resp = await client.get(
                            f"{info.ipc_url}/_ipc/health",
                            headers={"Authorization": f"Bearer {info.ipc_token}"},
                        )
                        if resp.status_code == 200:
                            return info
                    except Exception:  # noqa: BLE001
                        pass
                await asyncio.sleep(0.1)
        return None

    async def _run_secondary(self, lock: InstanceLock, *, standalone: bool) -> None:
        info = await self._wait_for_owner_info(lock)
        if info is None:
            self.logger.error("secondary: existing owner lock detected, but owner IPC is unreachable")
            return
        headers = {"Authorization": f"Bearer {info.ipc_token}"}
        if standalone:
            async with httpx.AsyncClient(timeout=5.0) as client:
                with contextlib.suppress(Exception):
                    await client.post(f"{info.ipc_url}/_ipc/show", headers=headers)
            return

        self.logger.info("secondary: multiplexing stdio MCP to owner pid=%d (%s)", info.pid, info.ipc_url)
        async with httpx.AsyncClient(timeout=None) as client:
            async def _proxy_invoke(name: str, arguments: dict[str, Any]) -> Any:
                resp = await client.post(
                    f"{info.ipc_url}/_ipc/tools/call",
                    headers=headers,
                    json={"name": name, "arguments": arguments},
                )
                data = resp.json()
                if resp.status_code != 200 or not data.get("ok"):
                    return {"ok": False, "code": "ipc_error", "message": data.get("error", f"HTTP {resp.status_code}")}
                if image := data.get("image"):
                    return ToolImage(base64.b64decode(image["data"]), image["mime"], data["result"])
                return data.get("result")

            async def _proxy_guide() -> str:
                resp = await client.get(f"{info.ipc_url}/_ipc/guide", headers=headers)
                data = resp.json()
                return str(data.get("guide", "")) if resp.status_code == 200 else ""

            server = self._build_mcp_server(_proxy_invoke, _proxy_guide)
            await server.run_stdio_async()
