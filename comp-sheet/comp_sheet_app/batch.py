"""ホスト AI チャンク行バッチ処理エンジン（内部 LLM 呼び出しゼロ）。

GUI の「▶ 試す」「▶▶ 全件を流してブックに書く」「↻ [要確認] だけ流し直す」または MCP ツール
`comp_sheet_batch(action='start')` でバッチジョブを開始し、ホスト AI（Claude Code / Antigravity 等）が
`comp_sheet_batch(action='next', limit=20)` で行チャンクを取得し、
`comp_sheet_batch(action='submit', results=...)` で結果を書き戻すことで進める。

- `mode == "trial"`: 結果をメモリ（`s.results` / `s.result_kind`）に反映し、ブック（`.xlsx`）は書き換えない。
- `mode in ("all", "redo")`: 人が直接直したセル（`s.human_cells`）を保護しつつ `s.pending_writes` へ積み、
  `_flush(s)` で `.xlsx` へアトミックに書き戻す（Excel で開かれていればロック解除まで待機）。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from comp_sdk import ToolRefused

from . import outside, persist, shell_bridge

VALID_MODES = ("trial", "all", "redo")
REF_BUDGET = 60_000


@dataclass
class BatchJob:
    """実行中の行バッチ処理ジョブ。"""

    job_id: str
    mode: str  # "trial" | "all" | "redo"
    how: str  # "skip" | "overwrite"
    target_rows: list[int]
    remaining_rows: list[int]
    in_flight_rows: list[int]
    instruction: str
    read_cols: list[str]
    write_cols: list[str]
    headers: dict[str, str]
    references: list[tuple[str, str]]
    started_at: float
    cancelled: bool = False
    references_sent: bool = False
    skipped_initial: int = 0
    done_rows: set[int] = field(default_factory=set)


def _flagged(v: Any) -> bool:
    return isinstance(v, str) and v.lstrip().startswith("[要確認]")


def _passes_filter(flt: dict[str, Any], row_cells: dict[str, str]) -> bool:
    col = str(flt.get("col") or "")
    op = str(flt.get("op") or "")
    val = str(flt.get("value") or "")
    cur = str(row_cells.get(col, ""))
    if op == "startswith":
        return cur.startswith(val)
    if op == "contains":
        return val in cur
    if op == "equals":
        return cur == val
    if op == "nonempty":
        return cur != ""
    if op == "empty":
        return cur == ""
    return True


def _default_target_rows(s: Any) -> list[int]:
    """表から絞り込み条件を満たすデータ行番号の一覧を求める。"""
    t = s.table or {}
    st = s.state
    hr = int(st.get("header_row") or 0)
    filters = list(st.get("filters") or [])
    out: list[int] = []
    for row in t.get("rows") or []:
        r = int(row.get("r") or 0)
        if r <= hr or row.get("hidden"):
            continue
        cells = row.get("c") or {}
        if not any(str(v) != "" for v in cells.values()):
            continue
        if all(_passes_filter(f, cells) for f in filters):
            out.append(r)
    return out


def _references(s: Any, limit: int = REF_BUDGET) -> list[tuple[str, str]]:
    """参考資料（人が選んだファイルや `sheet:<名>`）を (名前, 本文) で集める。"""
    out: list[tuple[str, str]] = []
    total = 0
    for p in s.state.get("refs") or []:
        if total >= limit:
            break
        sp = str(p)
        if sp.startswith("sheet:"):
            try:
                name = sp[len("sheet:") :]
                body = shell_bridge.sheet_reference(s.state["book"], name)[: max(0, limit - total)]
            except Exception as e:  # noqa: BLE001
                s.app.logger.warning("batch: 資料シートを読めません（飛ばします） %s: %s", sp, e)
                continue
            total += len(body)
            out.append((f"シート {name}", body))
            continue
        try:
            body = Path(sp).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as e:
            s.app.logger.warning("batch: 参考資料を読めません（飛ばします） %s: %s", sp, e)
            continue
        body = body[: max(0, limit - total)]
        total += len(body)
        out.append((Path(sp).name, body))
    return out


async def _materials_text(s: Any, limit: int) -> list[tuple[str, str]]:
    """ホワイトボードの資料（`app.materials`、expertise 以外）を (題名, 本文) で集める。"""
    if limit <= 0:
        return []
    mats = getattr(s.app, "materials", None)
    if mats is None:
        return []
    out: list[tuple[str, str]] = []
    used = 0
    try:
        items = [m for m in mats.list() if getattr(m, "kind", "") != "expertise"]
    except Exception as e:  # noqa: BLE001
        s.app.logger.warning("batch: 資料一覧を取得できません（飛ばします）: %s", e)
        return []
    for m in items:
        if used >= limit:
            break
        try:
            full = await mats._read_full_text(m)
        except Exception as e:  # noqa: BLE001
            s.app.logger.warning("batch: 資料『%s』を読めません（飛ばします）: %s", getattr(m, "title", ""), e)
            continue
        if not isinstance(full, str) or not full.strip():
            continue
        piece = full[: max(0, limit - used)]
        used += len(piece)
        out.append((str(getattr(m, "title", "") or getattr(m, "id", "資料")), piece))
    return out


async def _notify_host_agent(app: Any, message: str) -> dict[str, Any]:
    """`notify_agent`（またはホワイトボードの `enqueue_request`）で待機中のホスト AI を起床させる。"""
    try:
        return await app.notify_agent(message, speaker="human", wake_listener=True)
    except AttributeError:
        wb = shell_bridge.whiteboard_of(app)
        if wb is not None and hasattr(wb, "enqueue_request"):
            return await wb.enqueue_request(message, speaker="human", wake_listener=True)
        return {"ok": False, "code": "no_whiteboard", "listening": False}


async def start_batch(
    s: Any,
    mode: str,
    rows: list[int] | None = None,
    how: str = "",
) -> dict[str, Any]:
    """行バッチ処理ジョブを開始し、ホスト AI（`comp_sheet_listen` 待機中）を起床させる。"""
    from . import app as _app

    s.sync()
    _app.guard_bound(s)
    st = s.state

    mode = str(mode or "trial").strip()
    if mode not in VALID_MODES:
        raise ToolRefused(f"mode は {' / '.join(VALID_MODES)} のいずれかを指定してください: {mode!r}")
    if s.run.get("running") or getattr(s, "batch_job", None) is not None:
        raise ToolRefused("いま行バッチ処理を実行中です（止めてからやり直してください）")
    if not str(st.get("instruction") or "").strip():
        raise ToolRefused("指示を書いてください")
    if not (st.get("read_cols") or []):
        raise ToolRefused("読む列がありません（指示に読む列を書くか、列の札を「読む」にしてください）")
    if not (st.get("write_cols") or []):
        raise ToolRefused("書く列がありません（指示に「G列に…書く」のように列を書くか、列の札を「書く」にしてください）")

    if s.table is None or outside.changed(s):
        await asyncio.to_thread(_app._read_table, s)

    resolved_how = (
        how
        if how in ("skip", "overwrite")
        else ("overwrite" if st.get("on_filled") == "overwrite" else "skip")
    )

    hr = int(st.get("header_row") or 0)
    if rows is None:
        cand = _default_target_rows(s)
        if mode == "trial":
            cand = cand[: max(1, int(st.get("trial_n") or 10))]
    else:
        seen: set[int] = set()
        cand = []
        for raw_r in rows:
            ri = int(raw_r)
            if ri > hr and ri not in seen:
                seen.add(ri)
                cand.append(ri)

    rm = _app._row_map(s)
    skipped_initial = 0
    if mode in ("all", "trial") and resolved_how == "skip":
        keep: list[int] = []
        for r in cand:
            cells = rm.get(r, {})
            if all(cells.get(c) or f"{c}{r}" in s.human_cells for c in st["write_cols"]):
                skipped_initial += 1
                continue
            keep.append(r)
        cand = keep
    elif mode == "redo":
        cand = [
            r
            for r in cand
            if any(
                _flagged(rm.get(r, {}).get(c)) and f"{c}{r}" not in s.human_cells
                for c in st["write_cols"]
            )
        ]
        if not cand:
            raise ToolRefused(
                "[要確認] の行がありません（書く列の値が [要確認] で始まる行を流し直します）"
            )

    if not cand:
        raise ToolRefused(
            "流す行がありません（絞り込みの結果が 0 行・または書く列が全部埋まっています）"
        )

    refs = await asyncio.to_thread(_references, s, REF_BUDGET)
    refs += await _materials_text(s, max(0, REF_BUDGET - sum(len(b) for _, b in refs)))

    now = time.time()
    job = BatchJob(
        job_id=uuid.uuid4().hex[:12],
        mode=mode,
        how=resolved_how,
        target_rows=list(cand),
        remaining_rows=list(cand),
        in_flight_rows=[],
        instruction=str(st["instruction"]),
        read_cols=list(st["read_cols"]),
        write_cols=list(st["write_cols"]),
        headers=_app._headers(s),
        references=refs,
        started_at=now,
        cancelled=False,
        skipped_initial=skipped_initial,
    )
    s.batch_job = job

    if mode == "trial":
        s.prev_trial = {}
        for rk in list(s.result_kind):
            if s.result_kind[rk] == "trial":
                s.prev_trial[rk] = (s.results.get(rk, {}), s.result_kind.pop(rk))
                s.results.pop(rk, None)
    if mode in ("all", "redo") and st.get("book") and s.bound is None:
        s.bound = (st["book"], st["sheet"])

    s.run.update(
        {
            "mode": mode,
            "running": True,
            "done": 0,
            "total": len(cand),
            "errors": 0,
            "skipped": skipped_initial,
            "started": now,
            "message": "AI の行バッチ処理待ち（comp_sheet_batch の next/submit で進行）",
            "job_id": job.job_id,
            "on_filled": resolved_how,
            "notice": "",
        }
    )

    persist.tick(s, force=True)
    notify_msg = (
        f"行バッチ処理（{mode}・全 {len(cand)} 行）が開始されました。"
        "comp_sheet_batch(action='next', limit=20) で行チャンクを取得し、"
        "指示に従って処理して comp_sheet_batch(action='submit', results=...) で結果を返してください。"
    )
    notify_res = await _notify_host_agent(s.app, notify_msg)
    shell_bridge.pulse_bump(s)
    s.app.logger.info(
        "batch started: job=%s mode=%s rows=%d skipped=%d listening=%s",
        job.job_id,
        mode,
        len(cand),
        skipped_initial,
        notify_res.get("listening"),
    )
    return {
        "ok": True,
        "job_id": job.job_id,
        "mode": mode,
        "total": len(cand),
        "skipped": skipped_initial,
        "listening": bool(notify_res.get("listening")),
        "run": dict(s.run),
    }


def next_chunk(s: Any, limit: int = 20, include_references: bool = False) -> dict[str, Any]:
    """実行中のバッチジョブから次の最大 `limit`（1〜100）行を取り出して返す。"""
    from . import app as _app

    job: BatchJob | None = getattr(s, "batch_job", None)
    if job is None or job.cancelled:
        return {
            "ok": True,
            "finished": True,
            "running": False,
            "rows": [],
            "done": int(s.run.get("done", 0)),
            "total": int(s.run.get("total", 0)),
            "remaining": 0,
            "in_flight": 0,
            "message": "実行中の行バッチ処理はありません",
        }

    n = max(1, min(100, int(limit or 20)))
    batch_rows = job.remaining_rows[:n]
    job.remaining_rows = job.remaining_rows[n:]
    job.in_flight_rows.extend(batch_rows)

    if not batch_rows:
        return {
            "ok": True,
            "finished": len(job.in_flight_rows) == 0,
            "running": bool(s.run.get("running")),
            "job_id": job.job_id,
            "mode": job.mode,
            "rows": [],
            "done": int(s.run.get("done", 0)),
            "total": len(job.target_rows),
            "remaining": 0,
            "in_flight": len(job.in_flight_rows),
        }

    if s.table is None:
        _app._read_table(s)
    rm = _app._row_map(s)
    items: list[dict[str, Any]] = []
    for r in batch_rows:
        cells = rm.get(r, {})
        vals = {col: str(cells.get(col, "")) for col in job.read_cols}
        existing_write = {
            col: str(cells.get(col, ""))
            for col in job.write_cols
            if str(cells.get(col, "")) != ""
        }
        entry: dict[str, Any] = {"row": r, "values": vals}
        if existing_write:
            entry["existing_write_values"] = existing_write
        items.append(entry)

    out: dict[str, Any] = {
        "ok": True,
        "finished": False,
        "job_id": job.job_id,
        "mode": job.mode,
        "how": job.how,
        "instruction": job.instruction,
        "read_cols": list(job.read_cols),
        "write_cols": list(job.write_cols),
        "headers": dict(job.headers),
        "rows": items,
        "done": int(s.run.get("done", 0)),
        "total": len(job.target_rows),
        "remaining": len(job.remaining_rows),
        "in_flight": len(job.in_flight_rows),
    }
    if (not job.references_sent or include_references) and job.references:
        out["references"] = [{"name": name, "text": body} for name, body in job.references]
        job.references_sent = True
    return out


def submit_results(
    s: Any,
    results: dict[str, dict[str, str]] | None = None,
    errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    """ホスト AI が処理した行結果を受け取り、メモリと（all/redo なら）`.xlsx` へ反映する。"""
    from . import app as _app

    job: BatchJob | None = getattr(s, "batch_job", None)
    if job is None or job.cancelled:
        raise ToolRefused("実行中の行バッチ処理がありません")

    if s.table is None:
        _app._read_table(s)
    rm = _app._row_map(s)

    processed: set[int] = set()
    accepted = 0
    err_count = 0

    for raw_k, cols_val in (results or {}).items():
        try:
            r = int(str(raw_k).strip())
        except ValueError:
            continue
        if not isinstance(cols_val, dict):
            continue
        cleaned: dict[str, str] = {}
        for col_k, val in cols_val.items():
            col = str(col_k).strip().upper().removesuffix("列")
            if not col or not col.isalpha():
                continue
            cleaned[col] = "" if val is None else str(val)
        key = str(r)
        s.results[key] = cleaned
        s.result_kind[key] = "trial" if job.mode == "trial" else "pending"
        if job.mode in ("all", "redo"):
            for col, val in cleaned.items():
                addr = f"{col}{r}"
                cur = rm.get(r, {}).get(col, "")
                if addr not in s.human_cells and (
                    not cur
                    or job.how == "overwrite"
                    or (job.mode == "redo" and _flagged(cur))
                ):
                    s.pending_writes[addr] = val
        processed.add(r)
        job.done_rows.add(r)
        accepted += 1

    for raw_k, err_msg in (errors or {}).items():
        try:
            r = int(str(raw_k).strip())
        except ValueError:
            continue
        key = str(r)
        s.run["errors"] = int(s.run.get("errors", 0)) + 1
        first_w = job.write_cols[0] if job.write_cols else "A"
        s.results[key] = {first_w: f"[要確認] 処理に失敗: {err_msg}"}
        s.result_kind[key] = "error"
        processed.add(r)
        job.done_rows.add(r)
        err_count += 1

    if processed:
        job.in_flight_rows = [r for r in job.in_flight_rows if r not in processed]
        job.remaining_rows = [r for r in job.remaining_rows if r not in processed]

    s.run["done"] = len(job.done_rows)

    if job.mode in ("all", "redo") and s.pending_writes:
        _app._flush(s)

    finished = not job.remaining_rows and not job.in_flight_rows
    if finished:
        if job.mode in ("all", "redo") and s.pending_writes:
            _app._flush(s)
        s.run["running"] = False
        el = max(0.0, time.time() - float(s.run.get("started") or job.started_at))
        mode_label = {"trial": "試し", "redo": "[要確認] の流し直し"}.get(job.mode, "全件")
        skip_note = ""
        if job.skipped_initial:
            cols_txt = "・".join(f"{c}列" for c in job.write_cols)
            skip_note = f"・飛ばした {job.skipped_initial} 行（書く列 {cols_txt} に値あり）"
        msg = (
            f"{mode_label}: {s.run['done']}/{s.run['total']} 行・{el:.0f} 秒・失敗 {s.run['errors']}"
            + skip_note
        )
        s.run["message"] = msg
        book_note = (
            ""
            if job.mode == "trial" or not s.state.get("book")
            else f"（{Path(str(s.state['book'])).name} の「{s.state['sheet']}」）"
        )
        shell_bridge.chat(s, "system", msg + book_note)
        s.emit("run_finished", mode=job.mode, stopped=False)
        s.app.logger.info("batch finished: job=%s %s", job.job_id, msg)
        s.batch_job = None
        persist.tick(s, force=True)
    else:
        s.run["message"] = (
            f"処理中 {s.run['done']}/{s.run['total']} 行（残り {len(job.remaining_rows)} 行）"
        )
        persist.tick(s)

    shell_bridge.pulse_bump(s)
    return {
        "ok": True,
        "accepted": accepted,
        "errors": err_count,
        "done": int(s.run["done"]),
        "total": int(s.run["total"]),
        "remaining": 0 if finished else len(job.remaining_rows),
        "in_flight": 0 if finished else len(job.in_flight_rows),
        "finished": finished,
        "pending_writes": len(s.pending_writes),
        "locked": bool(s.run.get("locked")),
        "run": dict(s.run),
    }


def cancel_batch(s: Any) -> dict[str, Any]:
    """実行中の行バッチ処理を中断し、未書込セルがあればフラッシュする。"""
    from . import app as _app

    job: BatchJob | None = getattr(s, "batch_job", None)
    mode = job.mode if job is not None else str(s.run.get("mode") or "")
    if job is not None:
        job.cancelled = True
        s.batch_job = None
    if s.pending_writes:
        _app._flush(s)
    s.run["running"] = False
    s.run["message"] = (
        f"行バッチ処理を止めました（{s.run.get('done', 0)}/{s.run.get('total', 0)} 行完了）"
    )
    persist.tick(s, force=True)
    shell_bridge.pulse_bump(s)
    shell_bridge.chat(s, "system", s.run["message"])
    s.emit("run_finished", mode=mode, stopped=True)
    s.app.logger.info("batch cancelled: %s", s.run["message"])
    return {
        "ok": True,
        "cancelled": True,
        "run": dict(s.run),
        "pending_writes": len(s.pending_writes),
    }


def batch_status(s: Any) -> dict[str, Any]:
    """現在の行バッチ処理の状態を返す。"""
    job: BatchJob | None = getattr(s, "batch_job", None)
    return {
        "ok": True,
        "running": bool(s.run.get("running")),
        "job_id": job.job_id if job is not None else str(s.run.get("job_id") or ""),
        "mode": job.mode if job is not None else str(s.run.get("mode") or ""),
        "done": int(s.run.get("done", 0)),
        "total": int(s.run.get("total", 0)),
        "remaining": len(job.remaining_rows) if job is not None else 0,
        "in_flight": len(job.in_flight_rows) if job is not None else 0,
        "pending_writes": len(s.pending_writes),
        "locked": bool(s.run.get("locked")),
        "run": dict(s.run),
    }
