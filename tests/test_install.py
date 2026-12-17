"""install.bat and its self-check: what is declared is installed, also when only one app is asked for."""
from __future__ import annotations

from pathlib import Path

import pytest

from scripts.verify_env import missing_dependencies

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def checkout(tmp_path):
    """A small checkout (an SDK with the extra `semantic`, and an app that asks for it) with everything installed."""
    files = {
        "repo/pyproject.toml": '[project]\nname = "workspace"\n[project.optional-dependencies]\ndev = ["runner>=1"]\n',
        "repo/comp-sdk/pyproject.toml": '[project]\nname = "comp-sdk"\ndependencies = ["server"]\n'
                                        '[project.optional-dependencies]\nsemantic = ["vectors>=0.8"]\n',
        "repo/comp-a/pyproject.toml": '[project]\nname = "comp-a"\ndependencies = ["comp-sdk[semantic]>=0.1", "reader[pdf]",'
                                      ' "elsewhere; sys_platform == \'nowhere\'"]\n',
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    for name in ("workspace", "comp-sdk", "comp-a", "runner", "server", "vectors", "Pdf_Parser"):
        install(tmp_path, name)
    install(tmp_path, "reader", "Provides-Extra: pdf", "Requires-Dist: pdf-parser<2; extra == 'pdf'",
            "Provides-Extra: audio", "Requires-Dist: sounds; extra == 'audio'")
    return tmp_path


def install(root: Path, name: str, *more: str, version: str = "1.0") -> None:
    info = root / "site" / f"{name.replace('-', '_')}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text("\n".join(["Metadata-Version: 2.4", f"Name: {name}", f"Version: {version}", *more, ""]), encoding="utf-8")


def uninstall(root: Path, name: str) -> None:
    (root / "site" / f"{name}.dist-info" / "METADATA").unlink()


def check(root: Path) -> list[str]:
    return missing_dependencies(root / "repo", [str(root / "site")])


def test_a_whole_environment_passes(checkout):
    assert check(checkout) == []


def test_the_missing_part_of_an_extra_is_named_even_if_the_installed_sdk_does_not_know_the_extra(checkout):
    uninstall(checkout, "vectors")  # comp-sdk in "site" has no Provides-Extra, like one installed before the extra came
    assert check(checkout) == ["vectors>=0.8 (needed by comp-sdk) is not installed"]


def test_other_gaps_are_named(checkout):
    uninstall(checkout, "Pdf_Parser")
    install(checkout, "vectors", version="0.7")
    uninstall(checkout, "runner")
    assert check(checkout) == [
        "pdf-parser<2; extra == \"pdf\" (needed by reader) is not installed",
        "runner>=1 (needed by workspace) is not installed",
        "vectors>=0.8 (needed by comp-sdk) is not met by the installed vectors 0.7",
    ]
    install(checkout, "reader")
    assert "reader 1.0 has no extra 'pdf' (asked for by comp-a)" in check(checkout)


def test_this_environment_has_everything_declared():
    assert missing_dependencies(REPO) == []


def test_one_app_does_not_skip_the_sdk():
    """pip learns of the extras of comp-sdk only from its installed metadata, so it is refreshed before the app."""
    lines = [line.strip() for line in (REPO / "install.bat").read_text(encoding="ascii").splitlines()]
    single = lines.index("goto install_sdk")
    assert lines[single - 2] == "if defined TARGET_COMP ("
    sdk = lines.index(r'venv\Scripts\python.exe -m pip install -e ".\comp-sdk"')
    assert single < lines.index(":install_sdk") < sdk < lines.index(r'venv\Scripts\python.exe -m pip install -e ".\%TARGET_COMP%"')
