"""comp-pad の組み立て。"""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from pathlib import Path

from comp_sdk import App

from . import board as B
from .expertise import EXPERTISE
from .search import render_for_llm
from .intake import FIRST_DOC_NAME, Intake
from .recall import Recall
from .tools import register_tools
from .transfer import Transfer

ROOT = Path(__file__).resolve().parent.parent


def build_app(environ: Mapping[str, str] | None = None, root: Path | None = None) -> App:
    """`root` は試験で別の置き場から起こすときだけ渡す。"""
    base = Path(root) if root is not None else ROOT
    app = App(base, environ=environ)
    app.gui(base / "web", open_on_start=False)
    intake = Intake(app)
    app.whiteboard(
        format=B.FORMAT_NAME,
        suffix=".json",
        scratchpad="boxes",
        first_doc=FIRST_DOC_NAME,
        empty=B.empty,
        apply=B.apply,
        touches=B.touches,
        sniff=B.sniff,
        load=B.load,
        diff=B.diff,
        restore=B.restore,
        describe=B.describe,
        render_for_llm=partial(render_for_llm, intake.files),
    )
    app.expertise(**EXPERTISE)
    register_tools(app, intake, Recall(app, intake.files), Transfer(app, intake.files, FIRST_DOC_NAME))
    return app
