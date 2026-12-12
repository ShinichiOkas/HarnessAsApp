"""scripts/check_running.py - Detect running processes from *this* checkout's venv.

Used by install.bat before touching venv\\Scripts\\*.exe or site-packages.
Deliberately does NOT terminate any process (the user may be mid-work).

Exit codes:
  0 - confirmed no comp-* process running from this venv
  1 - confirmed running; install.bat must stop
  2 - could not determine; install.bat warns and proceeds
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

_TOKEN_RE = re.compile(r'"[^"]*"|\S+')

_PS_CMD = (
    "$j = [string](Get-CimInstance Win32_Process | "
    "Select-Object ProcessId,Name,ExecutablePath,CommandLine | "
    "ConvertTo-Json -Compress); "
    r"[Console]::Out.Write([regex]::Replace($j, '[^\x00-\x7F]', "
    r"{ param($m) '\u{0:x4}' -f [int][char]$m.Value }))"
)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _cmdline_args(cmdline: str) -> list[str]:
    tokens = _TOKEN_RE.findall(cmdline)
    return [t[1:-1] if len(t) >= 2 and t.startswith('"') and t.endswith('"') else t for t in tokens]


def _looks_like_comp_invocation(args: list[str], scripts_dir_norm: str, target_comp: str | None = None) -> bool:
    t_dash = target_comp.lower() if target_comp else None
    t_under = t_dash.replace("-", "_") if t_dash else None
    for idx, arg in enumerate(args):
        stripped = arg.strip().strip('"')
        normed = _norm(stripped)
        base = os.path.basename(normed)
        if normed.startswith(scripts_dir_norm + os.sep) and base.startswith("comp-"):
            if t_dash is None or base in (f"{t_dash}.exe", t_dash):
                return True
        low = stripped.lower().replace("/", "\\")
        if idx > 0:  # ignore argv[0] python.exe path
            if t_under is not None:
                if low.startswith(t_under) or f"\\{t_under}" in low or f"\\{t_dash}" in low:
                    return True
            elif low.startswith("comp_") or "\\comp_" in low or "\\comp-" in low:
                return True
    return False


def list_processes() -> list[dict]:
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _PS_CMD],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"powershell exited {completed.returncode}")
    output = (completed.stdout or b"").decode("utf-8", errors="replace").strip()
    if not output:
        return []
    data = json.loads(output)
    return [data] if isinstance(data, dict) else data


def find_running_from_venv(processes: list[dict], venv_dir: str, target_comp: str | None = None) -> list[dict]:
    scripts_dir = _norm(os.path.join(venv_dir, "Scripts"))
    venv_pythons = {
        _norm(os.path.join(scripts_dir, "python.exe")),
        _norm(os.path.join(scripts_dir, "pythonw.exe")),
    }
    t_dash = target_comp.lower() if target_comp else None
    matches = []
    for proc in processes:
        exe = proc.get("ExecutablePath") or ""
        if not exe:
            continue
        exe_norm = _norm(exe)
        base = os.path.basename(exe_norm)
        if exe_norm.startswith(scripts_dir + os.sep) and base.startswith("comp-") and base.endswith(".exe"):
            if t_dash is None or base == f"{t_dash}.exe":
                matches.append(proc)
        elif exe_norm in venv_pythons:
            args = _cmdline_args(proc.get("CommandLine") or "")
            if _looks_like_comp_invocation(args, scripts_dir, target_comp=target_comp):
                matches.append(proc)
    return matches


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venv-dir", required=True)
    parser.add_argument("--target", default=None, help="Optional companion folder name (e.g. comp-sheet) to check")
    args = parser.parse_args(argv)
    if not os.path.isdir(args.venv_dir):
        return 0
    try:
        processes = list_processes()
    except Exception as exc:  # noqa: BLE001
        print(f"  [WARN] Could not list running processes: {exc}")
        return 2
    matches = find_running_from_venv(processes, args.venv_dir, target_comp=args.target)
    if matches:
        print("  Companion process(es) currently running from this venv:")
        for m in matches:
            print(f"    {m.get('Name', '?')} (PID {m.get('ProcessId', '?')})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
