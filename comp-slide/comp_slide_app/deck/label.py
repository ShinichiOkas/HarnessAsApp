"""秘密度ラベルの**読み取り専用**判定（SLD-14・仕様 §7.1・D-7）。

**このモジュールはラベルのパーツに一切書かない**（付与・変更・除去のどれもしない）。zip を読むだけ。
判定は 2 通りのラベルの持ち方の**どちらか**（探針2-A・C。`custom.xml` だけ見ると探針のサンプルデッキで空振りする）:

1. `docMetadata/LabelInfo.xml` に `enabled="1"` かつ `removed` が `1` でない `label` がある
2. `docProps/custom.xml` に `MSIP_Label_<guid>_Enabled = true` のプロパティがある
"""
from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import asdict, dataclass, field
from xml.etree import ElementTree as ET

logger = logging.getLogger("comp_slide_app.deck.label")

LABEL_INFO_PART = "docMetadata/LabelInfo.xml"
CUSTOM_PROPS_PART = "docProps/custom.xml"
_MSIP_ENABLED = re.compile(r"^MSIP_Label_(?P<guid>[0-9A-Fa-f-]+)_Enabled$")

GUIDANCE_UNLABELED = "PowerPoint で開いてラベルを付けてください"


@dataclass
class LabelInfo:
    labeled: bool
    sources: list[str] = field(default_factory=list)  # "LabelInfo.xml" / "custom.xml"
    label_ids: list[str] = field(default_factory=list)
    guidance: str = ""  # ラベルが無いときの案内（画面に出す）

    def to_dict(self) -> dict:
        return asdict(self)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _from_label_info(xml: bytes) -> list[str]:
    root = ET.fromstring(xml)
    ids: list[str] = []
    for el in root.iter():
        if _local(el.tag) != "label":
            continue
        if el.get("enabled") == "1" and el.get("removed", "0") != "1":
            ids.append((el.get("id") or "").strip("{}"))
    return ids


def _from_custom_props(xml: bytes) -> list[str]:
    root = ET.fromstring(xml)
    ids: list[str] = []
    for prop in root.iter():
        if _local(prop.tag) != "property":
            continue
        m = _MSIP_ENABLED.match(prop.get("name") or "")
        if not m:
            continue
        value = "".join(prop.itertext()).strip().lower()
        if value == "true":
            ids.append(m.group("guid"))
    return ids


def read_label_info(data: bytes) -> LabelInfo:
    """pptx/potx のバイト列からラベル状態を読む（書かない）。壊れた XML は「判定できない＝なし」ではなく
    警告ログを残したうえで、そのパーツは**無いものとして**扱う（もう一方のパーツで判定を続ける）。"""
    sources: list[str] = []
    ids: list[str] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        logger.warning("label detection: not a zip package (%s)", exc)
        return LabelInfo(False, guidance=GUIDANCE_UNLABELED)
    with zf:
        names = set(zf.namelist())
        for part, parser, source in (
            (LABEL_INFO_PART, _from_label_info, "LabelInfo.xml"),
            (CUSTOM_PROPS_PART, _from_custom_props, "custom.xml"),
        ):
            if part not in names:
                continue
            try:
                found = parser(zf.read(part))
            except ET.ParseError as exc:
                logger.warning("label detection: %s is not well-formed XML (%s); treated as absent", part, exc)
                continue
            if found:
                sources.append(source)
                ids.extend(i for i in found if i not in ids)
    labeled = bool(sources)
    return LabelInfo(labeled, sources, ids, "" if labeled else GUIDANCE_UNLABELED)
