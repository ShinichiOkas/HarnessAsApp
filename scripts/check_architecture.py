"""scripts/check_architecture.py - Check every comp-* folder against docs/architecture.md.

    venv\\Scripts\\python.exe scripts\\check_architecture.py                  all folders
    venv\\Scripts\\python.exe scripts\\check_architecture.py --only comp-note one folder (repeatable)
    venv\\Scripts\\python.exe scripts\\check_architecture.py --static         skip starting the apps
    venv\\Scripts\\python.exe scripts\\check_architecture.py --json           machine-readable

Each violation is printed as `path:line: RULE-ID message`. Exit code: 0 = none, 1 = violations.

Companion folders are discovered (`comp-*` except `comp-sdk`); there is no list of apps to maintain.
There is deliberately no allowlist, ignore comment or per-app switch: fix the implementation instead.
The rule IDs and their meaning live in docs/architecture.md (rule G02 keeps the two in step).
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

SDK = "comp-sdk"
REPO = "(repo)"  # scope name of rules about the repository itself
DOC = "docs/architecture.md"
MAX_TOOLS = 8
CLONE_LINES = 8  # this many identical consecutive code lines in two folders = duplicated mechanism
VENDOR_NAMES = {"marked.min.js", "vis-network.min.js", "katex.min.js", "katex.min.css"}
VENDOR_DIRS = {"vendor", "katex"}
SKIP_DIRS = {"__pycache__", ".pytest_cache", "node_modules", "dist", "build"}
PROBE_TIMEOUT = 60.0
EXIT_TIMEOUT = 15.0

# Import roots that would re-implement what comp-sdk owns (MCP server, HTTP server, native window).
SDK_OWNED_IMPORTS = {
    "mcp", "fastmcp", "starlette", "uvicorn", "fastapi", "flask", "bottle", "tornado",
    "http.server", "socketserver", "wsgiref", "websockets", "webview", "tkinter",
}
LLM_IMPORTS = {
    "openai", "anthropic", "google.generativeai", "google.genai", "vertexai", "mistralai", "cohere",
    "ollama", "litellm", "langchain", "langchain_core", "langchain_openai", "langchain_anthropic",
    "llama_index", "llama_cpp", "transformers", "groq", "claude_agent_sdk",
}
LLM_DISTS = {
    "openai", "anthropic", "google-generativeai", "google-genai", "google-cloud-aiplatform", "mistralai",
    "cohere", "ollama", "litellm", "langchain", "langchain-core", "langchain-openai", "langchain-anthropic",
    "llama-index", "llama-cpp-python", "transformers", "groq", "claude-agent-sdk",
}
LLM_TEXT_RE = re.compile(
    r"(OPENAI|ANTHROPIC|GEMINI|GOOGLE_GENAI|MISTRAL|COHERE|GROQ)_API_KEY"
    r"|api\.openai\.com|api\.anthropic\.com|generativelanguage\.googleapis\.com|api\.mistral\.ai|api\.groq\.com"
)
HTTP_TRANSPORT_NAMES = {
    "run_sse_async", "run_streamable_http_async", "sse_app", "streamable_http_app",
    "sse_server", "streamable_http_server", "SseServerTransport", "StreamableHTTPServerTransport",
}
EXTERNAL_URL_RE = re.compile(r"https?://(?!127\.0\.0\.1|localhost|www\.w3\.org)", re.IGNORECASE)
# Constructs that make the browser fetch something; checked in bundled third-party files too.
EXTERNAL_LOAD_RE = re.compile(
    r"""(?:\b(?:src|href)\s*=\s*|url\(\s*|@import\s+|\bfetch\(\s*|\bimport\(\s*|importScripts\(\s*)"""
    r"""["']?(?:https?:)?//(?!127\.0\.0\.1|localhost|www\.w3\.org)""",
    re.IGNORECASE,
)
SDK_ROUTE_RE = re.compile(r"/_sdk/|/api/tools\b|/_ipc/")
LEGACY_RE = re.compile(r"mnemo", re.IGNORECASE)


@dataclass(frozen=True, order=True)
class Violation:
    folder: str
    path: str
    line: int
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule} {self.message}"


# ----------------------------------------------------------------------
# Source access
# ----------------------------------------------------------------------
def _walk(folder: Path, suffixes: set[str]) -> Iterator[Path]:
    if not folder.is_dir():
        return
    for p in sorted(folder.rglob("*")):
        if p.suffix.lower() not in suffixes or not p.is_file():
            continue
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in p.relative_to(folder).parts):
            continue
        yield p


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8-sig", errors="replace")


def _is_vendor(p: Path) -> bool:
    return p.name in VENDOR_NAMES or p.parent.name in VENDOR_DIRS


def _spaces(m: re.Match[str]) -> str:
    return re.sub(r"[^\r\n]", " ", m.group())


def blank_js_comments(text: str) -> str:
    """Replace JS comments with spaces, keeping every line number; strings and regexes stay."""
    out = list(text)
    i, n = 0, len(text)
    prev = ""  # last significant character, to tell a regex literal from a division

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] not in "\r\n":
                out[k] = " "

    while i < n:
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c in "\"'`":
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\":
                    j += 1
                elif text[j] == "\n" and c != "`":
                    break
                j += 1
            i, prev = j + 1, c
        elif c == "/" and (
            prev == "" or prev in "(,=:[!&|?{};+-*%<>~^" or re.search(r"\breturn\s*\Z", text[max(0, i - 12):i])
        ):
            j, in_class = i + 1, False
            while j < n and text[j] != "\n" and (in_class or text[j] != "/"):
                if text[j] == "\\":
                    j += 1
                elif text[j] == "[":
                    in_class = True
                elif text[j] == "]":
                    in_class = False
                j += 1
            i, prev = j + 1, "/"
        else:
            if not c.isspace():
                prev = c
            i += 1
    return "".join(out)


def code_of(p: Path) -> str:
    """File text without comments (line numbers unchanged). Python is handled through its AST instead."""
    text = _read(p)
    suffix = p.suffix.lower()
    if suffix == ".js":
        return blank_js_comments(text)
    if suffix == ".css":
        return re.sub(r"/\*.*?\*/", _spaces, text, flags=re.DOTALL)
    if suffix in (".html", ".htm"):
        return re.sub(r"<!--.*?-->", _spaces, text, flags=re.DOTALL)
    return text


class PyFile:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.text = _read(path)
        self.tree = ast.parse(self.text, filename=str(path))
        self.docstrings: dict[int, ast.Constant] = {}
        for node in ast.walk(self.tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
                v = body[0].value
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    self.docstrings[id(v)] = v

    def imports(self) -> Iterator[tuple[int, str, str]]:
        """(line, module, imported name or '') for absolute imports."""
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    yield node.lineno, a.name, ""
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                for a in node.names:
                    yield node.lineno, node.module, a.name

    def strings(self) -> Iterator[tuple[int, str]]:
        """String literals (f-string parts included), docstrings excluded."""
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in self.docstrings:
                yield node.lineno, node.value


class Folder:
    """One comp-* folder."""

    def __init__(self, repo: "Repo", path: Path) -> None:
        self.repo = repo
        self.path = path
        self.name = path.name
        self.is_sdk = self.name == SDK
        self.prefix = self.name.replace("-", "_")
        self.package = "comp_sdk" if self.is_sdk else f"{self.prefix}_app"
        self.package_dir = path / "src" / "comp_sdk" if self.is_sdk else path / self.package
        self.web_dir = self.package_dir / "assets" if self.is_sdk else path / "web"

    @cached_property
    def py(self) -> list[PyFile]:
        return [PyFile(p) for p in _walk(self.path, {".py"})]

    @cached_property
    def web(self) -> list[Path]:
        return list(_walk(self.web_dir, {".js", ".css", ".html", ".htm"}))

    @cached_property
    def manifest(self) -> dict[str, Any]:
        return _load_json(self.path / "comp_app.json")

    @cached_property
    def pyproject(self) -> dict[str, Any]:
        try:
            return tomllib.loads(_read(self.path / "pyproject.toml"))
        except (OSError, ValueError):
            return {}

    def at(self, rule: str, path: Path, line: int, message: str) -> Violation:
        return Violation(self.name, self.repo.rel(path), line, rule, message)


class Repo:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        dirs = sorted(p for p in self.root.iterdir() if p.is_dir() and p.name.startswith("comp-"))
        self.folders = [Folder(self, p) for p in dirs]
        self.apps = [f for f in self.folders if not f.is_sdk]

    def rel(self, p: Path) -> str:
        return p.relative_to(self.root).as_posix()

    @cached_property
    def app_api(self) -> set[str]:
        """Public names of `comp_sdk.App`, read from the SDK source."""
        src = self.root / SDK / "src" / "comp_sdk" / "_app.py"
        if not src.is_file():
            import importlib.util

            spec = importlib.util.find_spec("comp_sdk")
            if spec is None or not spec.origin:
                raise RuntimeError("comp_sdk is not available; run install.bat first")
            src = Path(spec.origin).parent / "_app.py"
        names: set[str] = set()
        for cls in ast.parse(_read(src)).body:
            if not isinstance(cls, ast.ClassDef) or cls.name != "App":
                continue
            names.update(n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
            for node in ast.walk(cls):
                if isinstance(node, ast.Assign):
                    targets: list[ast.expr] = node.targets
                elif isinstance(node, ast.AnnAssign):
                    targets = [node.target]
                else:
                    continue
                for t in targets:
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                        names.add(t.attr)
        return {n for n in names if not n.startswith("_")}


def _load_json(p: Path) -> dict[str, Any]:
    try:
        data = json.loads(_read(p))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _line_of(text: str, needle: str) -> int:
    for i, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return i
    return 1


def _under(module: str, roots: Iterable[str]) -> bool:
    return any(module == r or module.startswith(r + ".") for r in roots)


# ----------------------------------------------------------------------
# Static rules (the function name starts with the rule ID)
# ----------------------------------------------------------------------
FolderRule = Callable[[Folder], Iterable[Violation]]


def s01_required_files(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    pkg = f.package
    for rel in (
        "comp_app.json", "pyproject.toml", "web/index.html", f"skills/{f.name}/SKILL.md",
        f"{pkg}/__init__.py", f"{pkg}/__main__.py", f"{pkg}/app.py", f"{pkg}/expertise.py",
    ):
        if not (f.path / rel).is_file():
            yield f.at("S01", f.path / rel, 1, "必須ファイルがありません")
    if not list((f.package_dir / "expertise" / "rules").glob("*.md")):
        yield f.at("S01", f.package_dir / "expertise" / "rules", 1, "専門知識のルール（expertise/rules/*.md）がありません")


def s02_names_agree(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    mpath, ppath = f.path / "comp_app.json", f.path / "pyproject.toml"
    m, project = f.manifest, f.pyproject.get("project", {})
    if not m or not project:
        return  # S01 reports missing files
    mtext, ptext = _read(mpath), _read(ppath)
    for key, want in (("format", "comp-app/1"), ("id", f.name), ("tool_prefix", f.prefix), ("entry", f.package)):
        if m.get(key) != want:
            yield f.at("S02", mpath, _line_of(mtext, f'"{key}"'), f"{key} は {want!r} にします（いま {m.get(key)!r}）")
    if project.get("name") != f.name:
        yield f.at("S02", ppath, _line_of(ptext, "name"), f"project.name は {f.name!r} にします（いま {project.get('name')!r}）")
    target = f"{f.package}.__main__:main"
    if project.get("scripts", {}).get(f.name) != target:
        yield f.at("S02", ppath, _line_of(ptext, "[project.scripts]"), f"コマンド {f.name} = {target!r} を定義します")
    version = m.get("version")
    if project.get("version") != version:
        yield f.at("S02", ppath, _line_of(ptext, "version"), f"版 {project.get('version')} が comp_app.json の {version} と違います")
    for py in f.py:
        if py.path != f.package_dir / "__init__.py":
            continue
        for node in py.tree.body:
            if (
                isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets)
                and isinstance(node.value, ast.Constant)
                and node.value.value != version
            ):
                yield f.at("S02", py.path, node.lineno, f"__version__ が comp_app.json の {version} と違います")


def s03_registered(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    root = f.repo.root
    server = _load_json(root / ".mcp.json").get("mcpServers", {}).get(f.name)
    if not isinstance(server, dict) or f.package not in (server.get("args") or []):
        yield f.at("S03", root / ".mcp.json", 1, f"{f.name}（-m {f.package}）が登録されていません")
    readme = root / "README.md"
    if f"{f.name}/" not in (_read(readme) if readme.is_file() else ""):
        yield f.at("S03", readme, 1, f"リポジトリ構成に {f.name}/ がありません")
    for p in _walk(root / "tests", {".py"}):
        text = _read(p)
        if "stdio_client" in text and f'"{f.package}"' in text:
            return
    yield f.at("S03", root / "tests", 1, f"{f.package} を stdio MCP で起動する E2E テストがありません")


def d01_no_cross_app(f: Folder) -> Iterator[Violation]:
    others = {a.package for a in f.repo.apps} - {f.package}
    for py in f.py:
        for line, module, _ in py.imports():
            if _under(module, others):
                yield f.at("D01", py.path, line, f"ほかのコンパニオン（{module}）を import しています。共通部は comp_sdk へ移します")
    if f.is_sdk:
        names = {a.name for a in f.repo.apps} | {a.prefix for a in f.repo.apps} | others
        for py in f.py:
            for line, s in py.strings():
                if s in names:
                    yield f.at("D01", py.path, line, f"SDK が特定のコンパニオン（{s}）を名指ししています")


def _literal_getattr(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("getattr", "hasattr", "setattr")
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    ):
        return node.args[1].value
    return None


def _is_app(node: ast.AST) -> bool:
    """`app`, `<x>.app` or `getattr(<x>, "app", ...)` - how every companion spells its App instance."""
    if isinstance(node, ast.Name):
        return node.id == "app"
    if isinstance(node, ast.Attribute):
        return node.attr == "app"
    return _literal_getattr(node) == "app"


def _foreign_app_nodes(tree: ast.AST) -> set[int]:
    """Name nodes spelled `app` inside functions that bind `app` to something else (a COM object, for example)."""
    foreign: set[int] = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        values = [
            n.value for n in ast.walk(fn)
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "app" for t in n.targets)
        ]

        def sdk_app(v: ast.expr) -> bool:
            built = isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in ("App", "build_app")
            return built or _is_app(v) or (isinstance(v, ast.Constant) and v.value is None)

        if any(not sdk_app(v) for v in values):
            foreign.update(id(n) for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == "app")
    return foreign


def _reaches_app(node: ast.AST) -> bool:
    while not _is_app(node):
        if isinstance(node, ast.Attribute):
            node = node.value
        elif isinstance(node, ast.Call) and _literal_getattr(node) is not None:
            node = node.args[0]
        else:
            return False
    return True


def d02_public_sdk_api(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    api = f.repo.app_api
    for py in f.py:
        for line, module, name in py.imports():
            parts = module.split(".") + ([name] if name else [])
            if parts[0] == "comp_sdk" and any(p.startswith("_") and not p.startswith("__") for p in parts[1:]):
                yield f.at("D02", py.path, line, f"SDK の非公開モジュールから import しています: {'.'.join(parts)}")
        foreign = _foreign_app_nodes(py.tree)
        for node in ast.walk(py.tree):
            if isinstance(node, ast.Attribute):
                base, attr = node.value, node.attr
            elif isinstance(node, ast.Call) and (literal := _literal_getattr(node)):
                base, attr = node.args[0], literal
            else:
                continue
            if attr.startswith("__") or any(id(n) in foreign for n in ast.walk(base)):
                continue
            if attr.startswith("_") and _reaches_app(base):
                yield f.at("D02", py.path, node.lineno, f"App の非公開属性 .{attr} に触れています")
            elif _is_app(base) and attr not in api:
                yield f.at("D02", py.path, node.lineno, f"App に無い属性 .{attr} に触れています")
    for p in f.web:
        if p.suffix.lower() == ".js" and not _is_vendor(p):
            for i, text in enumerate(code_of(p).splitlines(), 1):
                for hit in dict.fromkeys(re.findall(r"\bComp[A-Z]\w*\._\w+", text)):
                    yield f.at("D02", p, i, f"UI キットの非公開部 {hit} に触れています")


def d03_no_sdk_routes(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    for py in f.py:
        for line, s in py.strings():
            if SDK_ROUTE_RE.search(s):
                yield f.at("D03", py.path, line, "SDK の HTTP 経路を直書きしています（URL は SDK の公開 API から得ます）")
    for p in f.web:
        if _is_vendor(p):
            continue
        for i, text in enumerate(code_of(p).splitlines(), 1):
            if SDK_ROUTE_RE.search(text):
                yield f.at("D03", p, i, "SDK の HTTP 経路を直書きしています（URL は UI キットか返り値から得ます）")


def d04_no_sdk_owned_imports(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    for py in f.py:
        for line, module, name in py.imports():
            if _under(module, SDK_OWNED_IMPORTS) or _under(f"{module}.{name}", SDK_OWNED_IMPORTS):
                yield f.at("D04", py.path, line, f"{module} は comp_sdk の持ち場です（MCP・HTTP サーバー・窓を自前で持ちません）")


def _code_lines(p: Path, py: PyFile | None = None) -> list[tuple[int, str]]:
    """(line number, text without whitespace) of the lines that carry code."""
    skip: set[int] = set()
    for node in (py.docstrings.values() if py else ()):
        skip.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    out = []
    for i, line in enumerate((py.text if py else code_of(p)).splitlines(), 1):
        s = re.sub(r"\s+", "", line)
        if i in skip or len(s) < 4 or (py and s.startswith("#")):
            continue
        out.append((i, s))
    return out


def d05_no_duplicates(repo: Repo) -> Iterator[Violation]:
    """CLONE_LINES identical consecutive code lines (comments, blanks and bracket-only lines ignored) in two folders."""
    windows: dict[tuple[str, ...], list[tuple[Folder, Path, int, int]]] = {}
    for f in repo.folders:
        sources = [(py.path, _code_lines(py.path, py)) for py in f.py]
        sources += [(p, _code_lines(p)) for p in f.web if p.suffix.lower() in (".js", ".css") and not _is_vendor(p)]
        for p, lines in sources:
            for k in range(len(lines) - CLONE_LINES + 1):
                part = lines[k:k + CLONE_LINES]
                windows.setdefault(tuple(s for _, s in part), []).append((f, p, part[0][0], part[-1][0]))
    spans: dict[tuple[str, Path], list[tuple[int, int, str]]] = {}
    for places in windows.values():
        if len({f.name for f, *_ in places}) < 2:
            continue
        ranked = sorted(places, key=lambda x: (not x[0].is_sdk, x[0].name))
        for f, p, a, b in places:
            if not f.is_sdk:  # the SDK copy is the one that stays
                other = next(x for x in ranked if x[0] is not f)
                spans.setdefault((f.name, p), []).append((a, b, f"{repo.rel(other[1])}:{other[2]}"))
    for (folder, p), items in spans.items():
        merged: list[tuple[int, int, str]] = []
        for a, b, other in sorted(items):
            if merged and a <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]), merged[-1][2])
            else:
                merged.append((a, b, other))
        for a, b, other in merged:
            yield Violation(folder, repo.rel(p), a, "D05", f"{a}〜{b} 行が {other} と同じ実装です。comp_sdk へ移して両方から使います")


def l01_no_llm(f: Folder) -> Iterator[Violation]:
    ppath = f.path / "pyproject.toml"
    project = f.pyproject.get("project", {})
    deps = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        deps.extend(extra)
    for dep in deps:
        dist = re.split(r"[^A-Za-z0-9._-]", dep.strip(), maxsplit=1)[0].lower()
        if re.sub(r"[-_.]+", "-", dist) in LLM_DISTS:
            yield f.at("L01", ppath, _line_of(_read(ppath), dep), f"LLM クライアント {dep} に依存しています")
    for py in f.py:
        for line, module, name in py.imports():
            if _under(module, LLM_IMPORTS) or _under(f"{module}.{name}", LLM_IMPORTS):
                yield f.at("L01", py.path, line, f"LLM クライアント {module} を import しています")
        for line, s in py.strings():
            if LLM_TEXT_RE.search(s):
                yield f.at("L01", py.path, line, "LLM API の鍵または接続先を持っています")
    for p in f.web:
        if not _is_vendor(p):
            for i, text in enumerate(code_of(p).splitlines(), 1):
                if LLM_TEXT_RE.search(text):
                    yield f.at("L01", p, i, "LLM API の鍵または接続先を持っています")


def _is_stdout(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr in ("stdout", "__stdout__")
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def m01_no_stdout(f: Folder) -> Iterator[Violation]:
    for py in f.py:
        for node in ast.walk(py.tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == "print" and not any(k.arg == "file" for k in node.keywords):
                yield f.at("M01", py.path, node.lineno, "print() は stdout の JSON-RPC を壊します（ロガーを使います）")
            elif any(_is_stdout(a) for a in (*node.args, *(k.value for k in node.keywords))):
                yield f.at("M01", py.path, node.lineno, "sys.stdout を出力先に渡しています")
            elif (
                isinstance(fn, ast.Attribute)
                and fn.attr in ("write", "writelines")
                and (_is_stdout(fn.value) or (isinstance(fn.value, ast.Attribute) and _is_stdout(fn.value.value)))
            ):
                yield f.at("M01", py.path, node.lineno, "sys.stdout へ書いています")


def m02_lazy_gui(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    for py in f.py:
        for node in ast.walk(py.tree):
            for k in node.keywords if isinstance(node, ast.Call) else ():
                if k.arg == "open_on_start" and not (isinstance(k.value, ast.Constant) and k.value.value is False):
                    yield f.at("M02", py.path, node.lineno, "起動時に窓を開く指定です（Lazy GUI: open_on_start=False）")


def m03_stdio_only(f: Folder) -> Iterator[Violation]:
    for py in f.py:
        for node in ast.walk(py.tree):
            name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""
            if name in HTTP_TRANSPORT_NAMES:
                yield f.at("M03", py.path, node.lineno, f"HTTP 系の MCP トランスポート（{name}）を使っています")


def p01_data_location(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    message = "データの置き場を自前で決めています（app.data_dir・app.home を使います）"
    for py in f.py:
        for node in ast.walk(py.tree):
            if isinstance(node, ast.Attribute) and (
                node.attr == "expanduser"
                or (node.attr == "home" and isinstance(node.value, ast.Name) and node.value.id == "Path")
            ):
                yield f.at("P01", py.path, node.lineno, message)
        for line, s in py.strings():
            if ".comp-apps" in s:
                yield f.at("P01", py.path, line, message)


def p02_no_environ(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    names = ("environ", "environb", "getenv")
    message = "環境変数を直接読んでいます（build_app(environ=) と CLI の指定が効きません。App 経由で得ます）"
    for py in f.py:
        for node in ast.walk(py.tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr in names
            ):
                yield f.at("P02", py.path, node.lineno, message)
        for line, module, name in py.imports():
            if module == "os" and name in names:
                yield f.at("P02", py.path, line, message)


def p03_logger_names(f: Folder) -> Iterator[Violation]:
    if f.is_sdk:
        return
    for py in f.py:
        for node in ast.walk(py.tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            called = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            if called == "getLogger" and not (
                len(node.args) == 1 and isinstance(node.args[0], ast.Name) and node.args[0].id == "__name__"
            ):
                yield f.at("P03", py.path, node.lineno, "ロガーは logging.getLogger(__name__) で作ります")


def u01_offline(f: Folder) -> Iterator[Violation]:
    for p in f.web:
        vendor = _is_vendor(p)
        for i, line in enumerate(_read(p).splitlines(), 1):
            if EXTERNAL_LOAD_RE.search(line) or (not vendor and EXTERNAL_URL_RE.search(line)):
                yield f.at("U01", p, i, "画面の資産が外部 URL を参照しています（同梱します）")


def u02_uses_shell(f: Folder) -> Iterator[Violation]:
    if f.is_sdk or not f.manifest:
        return
    mpath = f.path / "comp_app.json"
    if "scribe" not in ((f.manifest.get("ui") or {}).get("kit") or []):
        yield f.at("U02", mpath, _line_of(_read(mpath), '"kit"'), 'ui.kit に "scribe"（共通の殻）がありません')
    pages = [code_of(p) for p in f.web if p.suffix == ".js" and not _is_vendor(p)]
    if not any("CompScribe" in text and re.search(r"\.mount\(", text) for text in pages):
        yield f.at("U02", f.web_dir, 1, "共通の殻 CompScribe.mount(...) で画面を組んでいません")


def u03_kit_catalog(f: Folder) -> Iterator[Violation]:
    if not f.is_sdk:
        return
    cpath = f.web_dir / "comp-kit.json"
    groups = _load_json(cpath).get("groups") or {}
    for need in ("base", "md", "canvas", "scribe"):
        if need not in groups:
            yield f.at("U03", cpath, 1, f"UI キットの群 {need} がありません")
    for gname, g in groups.items():
        for rel in dict.fromkeys([*g.get("inject", []), *g.get("files", [])]):
            if not (f.web_dir / rel).is_file():
                yield f.at("U03", cpath, _line_of(_read(cpath), rel), f"群 {gname} の {rel} がありません")


def n01_no_legacy_name(f: Folder) -> Iterator[Violation]:
    for p in _walk(f.path, {".py", ".js", ".css", ".html", ".json", ".md", ".toml"}):
        if not _is_vendor(p):
            for i, line in enumerate(_read(p).splitlines(), 1):
                if LEGACY_RE.search(line):
                    yield f.at("N01", p, i, "旧プロジェクトの名前が残っています")


def t01_tests_isolated(repo: Repo) -> Iterator[Violation]:
    for p in _walk(repo.root / "tests", {".py"}):
        text = _read(p)
        starts = re.search(r"\b(StdioServerParameters|Popen|subprocess\.run)\(", text)
        if starts and not re.search(r"COMP_APP_HOME|COMP_APP_DATA_DIR|make_test_env", text):
            line = text.count("\n", 0, starts.start()) + 1
            yield Violation(REPO, repo.rel(p), line, "T01", "一時の COMP_APP_HOME / COMP_APP_DATA_DIR を渡さずにアプリを起動しています")
    conftest = repo.root / "tests" / "conftest.py"
    text = _read(conftest) if conftest.is_file() else ""
    if "COMP_APP_HOME" not in text or "autouse=True" not in text:
        yield Violation(REPO, "tests/conftest.py", 1, "T01", "全テストに一時の COMP_APP_HOME を渡す autouse の fixture がありません")


def g01_instruction_files(repo: Repo) -> Iterator[Violation]:
    a, b = repo.root / "CLAUDE.md", repo.root / "GEMINI.md"
    if not a.is_file() or not b.is_file() or a.read_bytes() != b.read_bytes():
        yield Violation(REPO, "GEMINI.md", 1, "G01", "CLAUDE.md と GEMINI.md の内容が違います")
    for name in ("CLAUDE.md", "README.md"):
        p = repo.root / name
        if not p.is_file() or DOC not in _read(p):
            yield Violation(REPO, name, 1, "G01", f"{DOC} への参照がありません")


def g02_doc_matches_checker(repo: Repo) -> Iterator[Violation]:
    p = repo.root / DOC
    documented: dict[str, int] = {}
    for i, line in enumerate((_read(p) if p.is_file() else "").splitlines(), 1):
        if m := re.match(r"\|\s*\*\*([A-Z]\d{2})\*\*\s*\|", line):
            documented.setdefault(m.group(1), i)
    for rule in sorted(set(RULES) - set(documented)):
        yield Violation(REPO, DOC, 1, "G02", f"検査しているルール {rule} が文書にありません")
    for rule in sorted(r for r in set(documented) - set(RULES) if not r.startswith("R")):
        yield Violation(REPO, DOC, documented[rule], "G02", f"ルール {rule} の検査がありません（機械で見ないものは R の番号にします）")


# ----------------------------------------------------------------------
# Runtime rules: start the real app over stdio in a throwaway home
# ----------------------------------------------------------------------
_PROBE_CODE = """
import importlib, logging, sys
pkg = sys.argv[1]
app = importlib.import_module(pkg + ".app").build_app()
app.on_start(lambda: logging.getLogger(pkg + ".architecture_probe").warning("ARCHITECTURE_PROBE"))
app.run(["--ui", "headless", *sys.argv[2:]])
"""


@dataclass
class Probe:
    """What a real stdio session with one companion showed."""

    error: str = ""
    tools: tuple[str, ...] = ()
    guide: str = ""
    bad_stdout: str = ""
    exited: bool = True
    log_reached: bool = True
    touched_user_home: bool = False
    workspace_files: tuple[str, ...] = ()
    scratchpad_docs: int = 0


def probe_app(f: Folder) -> Probe:
    """Start the app in a workspace and look at everything, then in scratchpad mode and only start it."""
    out = Probe()
    with tempfile.TemporaryDirectory(prefix="comp-arch-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp) / "work"
        work.mkdir()
        home = _run_session(f, out, Path(tmp) / "a", ["--workspace", str(work)], _ask_everything)
        logs = [p.read_text(encoding="utf-8", errors="replace") for p in home.rglob("app.jsonl")]
        out.log_reached = any("ARCHITECTURE_PROBE" in t for t in logs)
        out.workspace_files = tuple(sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file()))
        if not out.error:
            home = _run_session(f, out, Path(tmp) / "b", ["--scratchpad"], _ask_nothing)
            # The SDK keeps a history folder for every document that was ever opened.
            out.scratchpad_docs = len(list(home.glob(f"{f.name}/data/scribe/history/*")))
    return out


def _run_session(f: Folder, out: Probe, tmp: Path, where: list[str], talk: Callable[..., None]) -> Path:
    """One stdio session from start to exit in its own empty user folder. Returns its COMP_APP_HOME."""
    home, user = tmp / "comp-home", tmp / "user"
    home.mkdir(parents=True)
    user.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMP_")}
    env.update(
        COMP_APP_HOME=str(home), COMP_APP_UI="headless", USERPROFILE=str(user), HOME=str(user),
        PYTHONPATH=str(f.path), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1",
    )
    err_path = tmp / "stderr.txt"
    with open(err_path, "wb") as err:
        proc = subprocess.Popen(
            [sys.executable, "-P", "-c", _PROBE_CODE, f.package, *where],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, env=env, cwd=tmp,
        )
        try:
            lines = _talk(proc, f, out, talk)
            try:
                proc.stdin.close()  # type: ignore[union-attr]
            except OSError:
                pass  # already gone; `error` says so
            try:
                proc.wait(EXIT_TIMEOUT)
            except subprocess.TimeoutExpired:
                out.exited = False
        finally:
            if proc.poll() is None:
                proc.kill()  # only the process started above
                proc.wait()
        try:
            while (raw := lines.get(timeout=EXIT_TIMEOUT)) is not None:  # buffered output arrives at exit
                _parse_rpc(raw, out)
        except queue.Empty:
            out.exited = False  # a child process still holds stdout
    if out.error:
        tail = err_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:]
        out.error += f"（stderr: {tail[0][:300]}）" if tail else ""
    out.touched_user_home = out.touched_user_home or (user / ".comp-apps").exists()
    return home


def _ask_everything(ask: Callable[..., dict[str, Any]], f: Folder, out: Probe) -> None:
    out.tools = tuple(t["name"] for t in ask(2, "tools/list", {}).get("tools", []))
    contents = ask(3, "resources/read", {"uri": f"comp://{f.name}/guide"}).get("contents", [])
    out.guide = "\n".join(str(c.get("text", "")) for c in contents)


def _ask_nothing(ask: Callable[..., dict[str, Any]], f: Folder, out: Probe) -> None:
    """Initialize only; `on_start` has finished by the time the app answers."""


def _parse_rpc(raw: bytes, out: Probe) -> dict[str, Any] | None:
    """One stdout line as a JSON-RPC message; anything else is remembered as noise."""
    try:
        msg = json.loads(raw)
    except ValueError:
        msg = None
    if isinstance(msg, dict) and msg.get("jsonrpc") == "2.0":
        return msg
    out.bad_stdout = out.bad_stdout or raw.decode("utf-8", errors="replace").strip()[:120] or "(空行)"
    return None


def _talk(
    proc: subprocess.Popen[bytes], f: Folder, out: Probe, talk: Callable[..., None]
) -> "queue.Queue[bytes | None]":
    """Initialize, then let `talk` ask its questions. Returns the queue of stdout lines still to come."""
    lines: queue.Queue[bytes | None] = queue.Queue()

    def pump() -> None:
        for raw in proc.stdout:  # type: ignore[union-attr]
            lines.put(raw)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    deadline = time.monotonic() + PROBE_TIMEOUT

    def send(msg: dict[str, Any]) -> None:
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}).encode() + b"\n")  # type: ignore[union-attr]
        proc.stdin.flush()  # type: ignore[union-attr]

    def ask(ident: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        send({"id": ident, "method": method, "params": params})
        while True:
            raw = lines.get(timeout=max(0.1, deadline - time.monotonic()))
            if raw is None:
                lines.put(None)  # keep the end mark for the caller
                raise RuntimeError(f"{method} の途中で終了しました")
            msg = _parse_rpc(raw, out)
            if msg is not None and msg.get("id") == ident:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result") or {}

    try:
        ask(1, "initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "check-architecture", "version": "1"},
        })
        send({"method": "notifications/initialized"})
        talk(ask, f, out)
    except queue.Empty:
        out.error = f"{PROBE_TIMEOUT:.0f} 秒以内に応答しませんでした"
    except (RuntimeError, OSError) as exc:
        out.error = str(exc)
    return lines


def judge_probe(f: Folder, probe: Probe) -> Iterator[Violation]:
    app_py = f.package_dir / "app.py"
    skill = f.path / "skills" / f.name / "SKILL.md"
    if probe.error:
        yield f.at("M04", app_py, 1, f"stdio MCP として起動できません: {probe.error}")
        return
    if probe.bad_stdout:
        yield f.at("M04", app_py, 1, f"stdout に JSON-RPC 以外が出ています: {probe.bad_stdout}")
    if not probe.exited:
        yield f.at("M04", app_py, 1, f"stdin を閉じても {EXIT_TIMEOUT:.0f} 秒以内に終了しません")
    if probe.workspace_files:
        names = "・".join(probe.workspace_files[:3])
        yield f.at("M06", app_py, 1, f"起動しただけで作業フォルダーにファイルを作っています: {names}")
    if probe.scratchpad_docs:
        yield f.at("M06", app_py, 1, "スクラッチパッドで、起動しただけで文書を作っています")
    if len(probe.tools) > MAX_TOOLS:
        yield f.at("M05", app_py, 1, f"MCP ツールが {len(probe.tools)} 本あります（上限 {MAX_TOOLS}）")
    skill_text = _read(skill) if skill.is_file() else ""
    for t in probe.tools:
        if not t.startswith(f.prefix + "_"):
            yield f.at("M05", app_py, 1, f"ツール名 {t} が {f.prefix}_ で始まっていません")
        if f"`{t}`" not in skill_text:
            yield f.at("M05", skill, 1, f"MCP ツール {t} の説明がありません")
    guide = re.sub(r"\s+", "", probe.guide)
    for p in sorted((f.package_dir / "expertise" / "rules").glob("*.md")):
        if re.sub(r"\s+", "", _read(p)) not in guide:
            yield f.at("E01", p, 1, "このルールが操作ガイド（comp://<id>/guide）に載らず、AI に届きません")
    if not probe.log_reached:
        yield f.at("P04", app_py, 1, f"{f.package}.* のロガーの記録が app.jsonl に届きません")
    if probe.touched_user_home:
        yield f.at("P01", app_py, 1, "COMP_APP_HOME を渡しても ~/.comp-apps に書いています")


# ----------------------------------------------------------------------
# Registry
# ----------------------------------------------------------------------
FOLDER_RULES: tuple[FolderRule, ...] = (
    s01_required_files, s02_names_agree, s03_registered, d01_no_cross_app, d02_public_sdk_api, d03_no_sdk_routes,
    d04_no_sdk_owned_imports, l01_no_llm, m01_no_stdout, m02_lazy_gui, m03_stdio_only, p01_data_location,
    p02_no_environ, p03_logger_names, u01_offline, u02_uses_shell, u03_kit_catalog, n01_no_legacy_name,
)
REPO_RULES: tuple[Callable[[Repo], Iterable[Violation]], ...] = (
    d05_no_duplicates, t01_tests_isolated, g01_instruction_files, g02_doc_matches_checker,
)
RUNTIME_RULES = ("M04", "M05", "M06", "E01", "P04")
RULES: tuple[str, ...] = tuple(sorted(
    {fn.__name__[:3].upper() for fn in (*FOLDER_RULES, *REPO_RULES)} | set(RUNTIME_RULES)
))


def check_static(root: Path) -> list[Violation]:
    repo = Repo(root)
    found: set[Violation] = set()
    for f in repo.folders:
        for rule in FOLDER_RULES:
            found.update(rule(f))
    for repo_rule in REPO_RULES:
        found.update(repo_rule(repo))
    return sorted(found)


def check_runtime(root: Path, only: Iterable[str] = ()) -> list[Violation]:
    wanted = set(only)
    found: list[Violation] = []
    for f in Repo(root).apps:
        if not wanted or f.name in wanted:
            found.extend(judge_probe(f, probe_app(f)))
    return sorted(found)


def check(root: Path, only: Iterable[str] = (), *, runtime: bool = True) -> list[Violation]:
    wanted = set(only)
    found = [v for v in check_static(root) if not wanted or v.folder in wanted]
    if runtime:
        found += check_runtime(root, wanted)
    return sorted(found)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Check comp-* folders against {DOC}")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--only", action="append", default=[], metavar="comp-NAME", help="Check only this folder (repeatable)")
    parser.add_argument("--static", action="store_true", help="Skip the rules that start the apps (M04, M05, E01, P04)")
    parser.add_argument("--json", action="store_true", help="Print violations as JSON")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    known = {f.name for f in Repo(args.root).folders}
    if unknown := sorted(set(args.only) - known):
        parser.error(f"unknown folder(s): {', '.join(unknown)} (found: {', '.join(sorted(known))})")
    found = check(args.root, args.only, runtime=not args.static)
    if args.json:
        print(json.dumps([asdict(v) for v in found], ensure_ascii=False, indent=2))
        return 1 if found else 0
    for v in found:
        print(v)
    scope = ", ".join(args.only) or "all folders"
    print(f"{len(found)} violation(s) in {scope}. Rules: {DOC}" if found else f"OK: no violations in {scope}.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
