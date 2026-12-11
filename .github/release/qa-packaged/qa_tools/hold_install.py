"""Deterministic first-rename refusal helper for the packaged compact QA.

The Windows product retries the very first directory rename a bounded number of
times on access-denied / sharing-violation / lock-violation and then fails closed
before any mutation. This tool reproduces that precondition honestly:

  1. self-probe: open a throwaway directory with backup semantics and no
     FILE_SHARE_DELETE, then try to rename it. Windows must refuse with WinError
     32. If it does not, the caller gets a refusal, never a fake PASS.
  2. hold: open the real install root the same way.
  3. wait for a release signal, then close the handle.

It never edits product files and never fabricates a refusal.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

GENERIC_READ = 0x80000000
FILE_LIST_DIRECTORY = 0x00000001
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
DELETE = 0x00010000
FILE_SHARE_DELETE = 0x00000004
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def open_dir_for_delete(path: Path):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    handle = kernel32.CreateFileW(
        str(path),
        DELETE,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle in (None, INVALID_HANDLE_VALUE):
        raise OSError(ctypes.get_last_error(), f"DELETE open refused: {path}")
    return kernel32, handle


def open_dir_no_delete(path: Path):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    last = 0
    for access in (FILE_LIST_DIRECTORY, GENERIC_READ):
        handle = kernel32.CreateFileW(
            str(path),
            access,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if handle not in (None, INVALID_HANDLE_VALUE):
            return kernel32, handle
        last = ctypes.get_last_error()
    raise OSError(last, f"CreateFileW refused the directory handle: {path}")


def close_handle(kernel32, handle) -> None:
    try:
        kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - closing is best effort
        pass


def probe(work: Path) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    source = work / "probe-source"
    target = work / "probe-target"
    source.mkdir(exist_ok=True)
    if target.exists():
        target.rmdir()
    kernel32, handle = open_dir_no_delete(source)
    try:
        try:
            os.replace(source, target)
        except OSError as exc:
            return {
                "ok": getattr(exc, "winerror", None) == 32,
                "winerror": getattr(exc, "winerror", None),
                "errno": getattr(exc, "errno", None),
                "detail": str(exc),
            }
        else:
            os.replace(target, source)
            return {"ok": False, "winerror": 0, "detail": "rename unexpectedly succeeded"}
    finally:
        close_handle(kernel32, handle)
        for path in (source, target):
            try:
                path.rmdir()
            except OSError:
                pass


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--install-root", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--ready-file", required=True)
    parser.add_argument("--release-file", required=True)
    parser.add_argument("--result-file", required=True)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)

    work = Path(args.work_dir)
    install = Path(args.install_root)
    ready = Path(args.ready_file)
    release = Path(args.release_file)
    result_path = Path(args.result_file)

    if args.verify_only:
        try:
            kernel32, handle = open_dir_for_delete(install)
            close_handle(kernel32, handle)
            payload = {"ok": True, "status": "released", "delete_open": True}
            code = 0
        except OSError as exc:
            payload = {
                "ok": False,
                "status": "still-held",
                "delete_open": False,
                "winerror": getattr(exc, "winerror", None),
                "detail": str(exc),
            }
            code = 4
        write_json(result_path, payload)
        print(json.dumps(payload, sort_keys=True))
        return code

    probe_result = probe(work)
    if not probe_result["ok"]:
        write_json(
            result_path,
            {
                "ok": False,
                "status": "blocked",
                "phase": "probe",
                "probe": probe_result,
                "time": time.time(),
            },
        )
        return 3

    kernel32, handle = open_dir_no_delete(install)
    write_json(
        ready,
        {
            "ok": True,
            "pid": os.getpid(),
            "install_root": str(install),
            "probe": probe_result,
            "time": time.time(),
        },
    )

    deadline = time.time() + max(1, args.timeout)
    released = False
    while time.time() < deadline:
        if release.exists():
            released = True
            break
        time.sleep(0.1)

    close_handle(kernel32, handle)
    write_json(
        result_path,
        {
            "ok": released,
            "status": "released" if released else "timeout",
            "phase": "hold",
            "probe": probe_result,
            "released": released,
            "time": time.time(),
        },
    )
    return 0 if released else 4


if __name__ == "__main__":
    raise SystemExit(main())
