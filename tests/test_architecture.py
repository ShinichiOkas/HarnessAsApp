"""docs/architecture.md rules: the real repository must pass, and every rule must be able to fail.

Do not skip, xfail or filter anything here when a rule turns red: fix the implementation.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts import check_architecture as C  # noqa: E402

SCOPES = [f.name for f in C.Repo(REPO_ROOT).folders] + [C.REPO]
APPS = [f.name for f in C.Repo(REPO_ROOT).apps]
STATIC_RULES = [r for r in C.RULES if r not in C.RUNTIME_RULES]


def _report(found: list[C.Violation]) -> str:
    return f"{len(found)} violation(s) of {C.DOC}:\n" + "\n".join(map(str, found))


# ----------------------------------------------------------------------
# The real repository
# ----------------------------------------------------------------------
@pytest.fixture(scope="module")
def static_found() -> list[C.Violation]:
    return C.check_static(REPO_ROOT)


@pytest.mark.parametrize("scope", SCOPES)
def test_repository_follows_static_rules(static_found, scope):
    found = [v for v in static_found if v.folder == scope]
    assert not found, _report(found)


@pytest.mark.parametrize("app", APPS)
def test_app_follows_runtime_rules(app):
    found = C.check_runtime(REPO_ROOT, [app])
    assert not found, _report(found)


# ----------------------------------------------------------------------
# A minimal compliant repository, then one broken thing at a time
# ----------------------------------------------------------------------
APP_PY = '''"""comp-demo."""
from __future__ import annotations

import logging
from pathlib import Path

from comp_sdk import App
from comp_sdk import markdown_board as MB

from .expertise import SYSTEM

logger = logging.getLogger(__name__)


def build_app(environ=None, root=None) -> App:
    app = App(root or Path(__file__).resolve().parent.parent, environ=environ)
    app.gui("web", open_on_start=False)
    app.whiteboard(first_doc="無題", **MB.whiteboard_kwargs(format="comp-demo/1", scratchpad="docs"))
    app.expertise(name="demo", system=SYSTEM, knowledge_dir="comp_demo_app/expertise")
    return app
'''
COMMON_TOOLS = ("docs", "read", "write", "reply", "listen", "materials")


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _add_app(root: Path, name: str) -> None:
    pkg = name.replace("-", "_") + "_app"
    prefix = name.replace("-", "_")
    _write(root, f"{name}/comp_app.json", json.dumps({
        "format": "comp-app/1", "id": name, "tool_prefix": prefix, "label": name, "version": "0.1.0", "entry": pkg,
        "ui": {"kit": ["scribe"], "scribe": {"layout": "document"}},
    }, indent=2))
    _write(root, f"{name}/pyproject.toml", (
        f'[project]\nname = "{name}"\nversion = "0.1.0"\ndependencies = [\n    "comp-sdk>=0.1.0",\n]\n\n'
        f'[project.scripts]\n{name} = "{pkg}.__main__:main"\n'
    ))
    _write(root, f"{name}/{pkg}/__init__.py", '__version__ = "0.1.0"\n')
    _write(root, f"{name}/{pkg}/__main__.py", "from .app import build_app\n\n\ndef main():\n    build_app().run()\n")
    _write(root, f"{name}/{pkg}/app.py", APP_PY.replace("comp-demo", name).replace("comp_demo", prefix))
    _write(root, f"{name}/{pkg}/expertise.py", (
        "from pathlib import Path\n\n"
        'SYSTEM = (Path(__file__).parent / "expertise" / "rules" / "rule.md").read_text(encoding="utf-8")\n'
    ))
    _write(root, f"{name}/{pkg}/expertise/rules/rule.md", f"# {name}\n\n- この作法が AI に届く\n")
    _write(root, f"{name}/web/index.html", "<!DOCTYPE html>\n<html><head></head><body></body></html>\n")
    _write(root, f"{name}/web/app.js", "window.CompScribe.mount({});\n")
    _write(root, f"{name}/skills/{name}/SKILL.md", "".join(f"- `{prefix}_{t}`\n" for t in COMMON_TOOLS))


def _register(root: Path, names: list[str]) -> None:
    pkgs = {n: n.replace("-", "_") + "_app" for n in names}
    _write(root, ".mcp.json", json.dumps({"mcpServers": {n: {"command": "python", "args": ["-m", p]} for n, p in pkgs.items()}}))
    _write(root, "README.md", f"{C.DOC}\n" + "".join(f"├── {n}/\n" for n in names))
    for p in pkgs.values():
        _write(root, f"tests/test_{p}.py", f'from mcp.client.stdio import stdio_client\nENV = "COMP_APP_HOME"\nARGS = ["-m", "{p}"]\n')


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    _add_app(root, "comp-demo")
    _register(root, ["comp-demo"])
    _write(root, "comp-sdk/src/comp_sdk/__init__.py", "")
    _write(root, "comp-sdk/src/comp_sdk/_app.py", (REPO_ROOT / "comp-sdk/src/comp_sdk/_app.py").read_text(encoding="utf-8"))
    _write(root, "comp-sdk/src/comp_sdk/assets/kit.js", "")
    groups = {g: {"inject": ["kit.js"], "files": ["kit.js"]} for g in ("base", "md", "canvas", "scribe")}
    _write(root, "comp-sdk/src/comp_sdk/assets/comp-kit.json", json.dumps({"groups": groups}, indent=2))
    _write(root, "tests/conftest.py", 'autouse=True\nNAME = "COMP_APP_HOME"\n')
    for name in ("CLAUDE.md", "GEMINI.md"):
        _write(root, name, f"{C.DOC}\n")
    _write(root, C.DOC, "".join(f"| **{r}** | x |\n" for r in C.RULES))
    return root


def test_compliant_repository_has_no_violations(repo):
    assert C.check_static(repo) == []


def _append(rel: str, text: str):
    def change(root: Path) -> None:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        with open(root / rel, "a", encoding="utf-8") as fh:
            fh.write(text)

    return change


def _swap(rel: str, old: str, new: str):
    def change(root: Path) -> None:
        p = root / rel
        text = p.read_text(encoding="utf-8")
        assert old in text
        p.write_text(text.replace(old, new), encoding="utf-8")

    return change


def _remove(rel: str):
    return lambda root: (root / rel).unlink()


def _second_app(root: Path) -> None:
    _add_app(root, "comp-twin")
    _write(root, "comp-twin/comp_twin_app/app.py", "def build_app():\n    raise NotImplementedError\n")
    _register(root, ["comp-demo", "comp-twin"])


def _duplicate(rel: str, comment: str):
    """The same 8 code lines in two apps, indented and commented differently."""
    def change(root: Path) -> None:
        _second_app(root)
        names = [f"alpha_{i}" for i in range(8)]
        for name, pad, note in (("demo", "", ""), ("twin", "    ", f"{comment} another comment\n")):
            body = "".join(f"{pad}{n} = [{i}, {i}]\n{note}" for i, n in enumerate(names))
            text = f"if True:\n{body}" if pad and comment == "#" else body
            _write(root, f"comp-{name}/{rel.format(name=name)}", text)

    return change


APP = "comp-demo/comp_demo_app/app.py"
MOD = "comp-demo/comp_demo_app/mod.py"
JS = "comp-demo/web/app.js"

# (rule, what breaks it, file the violation points at)
BROKEN = [
    ("S01", _remove("comp-demo/skills/comp-demo/SKILL.md"), "comp-demo/skills/comp-demo/SKILL.md"),
    ("S01", _remove("comp-demo/comp_demo_app/expertise/rules/rule.md"), "comp-demo/comp_demo_app/expertise/rules"),
    ("S02", _swap("comp-demo/comp_app.json", '"tool_prefix": "comp_demo"', '"tool_prefix": "demo"'), "comp-demo/comp_app.json"),
    ("S02", _swap("comp-demo/pyproject.toml", 'version = "0.1.0"', 'version = "0.2.0"'), "comp-demo/pyproject.toml"),
    ("S02", _swap("comp-demo/comp_demo_app/__init__.py", "0.1.0", "0.2.0"), "comp-demo/comp_demo_app/__init__.py"),
    ("S03", lambda root: _write(root, ".mcp.json", "{}"), ".mcp.json"),
    ("S03", lambda root: _write(root, "README.md", C.DOC), "README.md"),
    ("S03", _remove("tests/test_comp_demo_app.py"), "tests"),
    ("D01", lambda root: (_second_app(root), _append(MOD, "from comp_twin_app import app\n")(root)), MOD),
    ("D01", _append("comp-sdk/src/comp_sdk/extra.py", 'SPECIAL = "comp-demo"\n'), "comp-sdk/src/comp_sdk/extra.py"),
    ("D02", _append(MOD, "from comp_sdk._types import Op\n"), MOD),
    ("D02", _append(MOD, "def f(app):\n    return app._wb\n"), MOD),
    ("D02", _append(MOD, 'def f(s):\n    return getattr(getattr(s, "app", None), "files", None)\n'), MOD),
    ("D02", _append(MOD, "def f(s):\n    s.app._mine = 1\n"), MOD),
    ("D02", _append(JS, "CompScribe._internals.shell();\n"), JS),
    ("D03", _append(MOD, 'URL = f"/_sdk/data/previews/{1}"\n'), MOD),
    ("D03", _append(JS, "fetch('/api/tools/x');\n"), JS),
    ("D04", _append(MOD, "from mcp.server.fastmcp import FastMCP\n"), MOD),
    ("D04", _append(MOD, "from http import server\n"), MOD),
    ("D05", _duplicate("comp_{name}_app/same.py", "#"), "comp-demo/comp_demo_app/same.py"),
    ("D05", _duplicate("web/same.js", "//"), "comp-demo/web/same.js"),
    ("L01", _append(MOD, "import anthropic\n"), MOD),
    ("L01", _append(MOD, 'KEY = "OPENAI_API_KEY"\n'), MOD),
    ("L01", _swap("comp-demo/pyproject.toml", '"comp-sdk>=0.1.0",', '"comp-sdk>=0.1.0",\n    "google_genai>=1",'), "comp-demo/pyproject.toml"),
    ("M01", _append(MOD, 'print("hello")\n'), MOD),
    ("M01", _append(MOD, 'import sys\nsys.stdout.buffer.write(b"x")\n'), MOD),
    ("M01", _append("comp-sdk/src/comp_sdk/extra.py", "import sys\nprint(1, file=sys.stdout)\n"), "comp-sdk/src/comp_sdk/extra.py"),
    ("M02", _swap(APP, "open_on_start=False", "open_on_start=True"), APP),
    ("M03", _append("comp-sdk/src/comp_sdk/extra.py", "async def f(s):\n    await s.run_streamable_http_async()\n"), "comp-sdk/src/comp_sdk/extra.py"),
    ("P01", _append(MOD, "from pathlib import Path\nD = Path.home()\n"), MOD),
    ("P01", _append(MOD, 'D = "C:/x/.comp-apps/data"\n'), MOD),
    ("P02", _append(MOD, 'import os\nX = os.environ.get("COMP_DEMO_X")\n'), MOD),
    ("P02", _append(MOD, "from os import getenv\n"), MOD),
    ("P03", _append(MOD, 'import logging\nlog = logging.getLogger("demo")\n'), MOD),
    ("U01", _append("comp-demo/web/index.html", '<script src="https://cdn.example.com/x.js"></script>\n'), "comp-demo/web/index.html"),
    ("U01", _append("comp-demo/web/vendor/lib.js", 'x.innerHTML = "<img src=//cdn.example.com/x.png>";\n'), "comp-demo/web/vendor/lib.js"),
    ("U02", _swap("comp-demo/comp_app.json", '"scribe"\n', '"canvas"\n'), "comp-demo/comp_app.json"),
    ("U02", lambda root: _write(root, JS, "// CompScribe.mount({})\n"), "comp-demo/web"),
    ("U03", _remove("comp-sdk/src/comp_sdk/assets/kit.js"), "comp-sdk/src/comp_sdk/assets/comp-kit.json"),
    ("N01", _append("comp-demo/comp_demo_app/expertise/rules/rule.md", "mne" + "mo\n"), "comp-demo/comp_demo_app/expertise/rules/rule.md"),
    ("T01", _append("tests/test_leaky.py", "Popen([])\n"), "tests/test_leaky.py"),
    ("T01", _remove("tests/conftest.py"), "tests/conftest.py"),
    ("G01", _append("CLAUDE.md", "more\n"), "GEMINI.md"),
    ("G02", lambda root: _write(root, C.DOC, "| **Z99** | x |\n"), C.DOC),
]


@pytest.mark.parametrize("rule,change,path", BROKEN, ids=[f"{r}-{i}" for i, (r, _, _) in enumerate(BROKEN)])
def test_each_static_rule_can_fail(repo, rule, change, path):
    change(repo)
    found = C.check_static(repo)
    assert (rule, path) in {(v.rule, v.path) for v in found}, _report(found)
    assert {v.rule for v in found} == {rule}, "only the broken rule may fire:\n" + _report(found)


def test_every_static_rule_has_a_failing_example():
    assert {r for r, _, _ in BROKEN} == set(STATIC_RULES)


def test_violation_points_at_the_line(repo):
    _append(MOD, "# one\n# two\nimport anthropic\n")(repo)
    assert [(v.path, v.line, v.rule) for v in C.check_static(repo)] == [(MOD, 3, "L01")]


def test_comments_docstrings_and_foreign_objects_are_not_violations(repo):
    _append(MOD, (
        '"""print(), /_sdk/data, OPENAI_API_KEY and ~/.comp-apps in prose."""\n'
        "# import openai\n\n"
        "def com(client):\n"
        '    app = client.DispatchEx("PowerPoint.Application")\n'
        "    app.Quit()\n"
    ))(repo)
    _append(JS, "/* fetch('/api/tools/x') */ // CompScribe._internals\n")(repo)
    assert C.check_static(repo) == []


def test_new_companion_folder_is_found_without_configuration(repo):
    (repo / "comp-later").mkdir()
    assert {v.folder for v in C.check_static(repo)} == {"comp-later"}


def test_only_limits_the_report_and_sets_the_exit_code(repo, capsys):
    _append(MOD, "import anthropic\n")(repo)
    assert C.main(["--root", str(repo), "--static", "--only", "comp-sdk"]) == 0
    assert C.main(["--root", str(repo), "--static", "--only", "comp-demo"]) == 1
    assert f"{MOD}:1: L01" in capsys.readouterr().out


# ----------------------------------------------------------------------
# Runtime rules, against a real process
# ----------------------------------------------------------------------
def _demo(repo: Path) -> C.Folder:
    return next(f for f in C.Repo(repo).apps if f.name == "comp-demo")


def _probe_rules(repo: Path) -> set[str]:
    f = _demo(repo)
    return {v.rule for v in C.judge_probe(f, C.probe_app(f))}


def test_runtime_probe_reads_a_real_session(repo):
    f = _demo(repo)
    probe = C.probe_app(f)
    assert probe.error == ""
    assert set(probe.tools) == {f"comp_demo_{t}" for t in COMMON_TOOLS}
    assert probe.exited and not probe.bad_stdout and not probe.touched_user_home
    assert list(C.judge_probe(f, probe)) == []


def test_m04_stdout_noise(repo):
    _append(APP, '\nprint("noise")\n')(repo)
    assert "M04" in _probe_rules(repo)


def test_m04_app_that_cannot_start(repo):
    _append(APP, '\nraise RuntimeError("broken")\n')(repo)
    assert "M04" in _probe_rules(repo)


def test_m05_tool_without_prefix_and_description(repo):
    _swap(APP, "    return app\n", "    app.tool(lambda: 1, name='stray')\n    return app\n")(repo)
    found = [v for v in C.judge_probe(_demo(repo), C.probe_app(_demo(repo))) if v.rule == "M05"]
    assert len(found) == 2, _report(found)


def test_e01_rule_text_missing_from_the_guide(repo):
    _write(repo, "comp-demo/comp_demo_app/expertise/rules/unused.md", "- どこにも載らない作法\n")
    _swap(APP, ', knowledge_dir="comp_demo_app/expertise"', "")(repo)
    assert "E01" in _probe_rules(repo)


def test_p04_module_logger_cut_off_from_the_file(repo):
    _swap(APP, "    return app\n", (
        "\n    @app.on_start\n    def cut():\n"
        "        logging.getLogger('comp_demo_app').handlers.clear()\n\n    return app\n"
    ))(repo)
    assert "P04" in _probe_rules(repo)


def test_m06_start_writes_into_the_workspace(repo):
    _swap(APP, "    return app\n", (
        "\n    @app.on_start\n    async def first():\n"
        "        if app.workspace_dir:\n            (app.workspace_dir / 'first.md').write_text('x')\n\n    return app\n"
    ))(repo)
    assert "M06" in _probe_rules(repo)


def test_m06_start_creates_a_scratchpad_document(repo):
    _swap(APP, "    return app\n", (
        "\n    @app.on_start\n    async def first():\n"
        "        if app.workspace_dir is None:\n            await app.home.new_doc('first')\n\n    return app\n"
    ))(repo)
    f = _demo(repo)
    found = [v.message for v in C.judge_probe(f, C.probe_app(f)) if v.rule == "M06"]
    assert found == ["スクラッチパッドで、起動しただけで文書を作っています"]


@pytest.mark.parametrize("rule,change", [
    ("M04", {"exited": False}),
    ("M06", {"workspace_files": ("first.md",)}),
    ("M05", {"tools": tuple(f"comp_demo_{i}" for i in range(C.MAX_TOOLS + 1))}),
    ("P01", {"touched_user_home": True}),
    ("P04", {"log_reached": False}),
])
def test_runtime_verdicts(repo, rule, change):
    f = _demo(repo)
    good = C.Probe(tools=tuple(f"comp_demo_{t}" for t in COMMON_TOOLS), guide="# comp-demo\n\n- この作法が AI に届く")
    assert list(C.judge_probe(f, good)) == []
    assert rule in {v.rule for v in C.judge_probe(f, C.Probe(**{**good.__dict__, **change}))}
