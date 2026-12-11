"""Bounded Windows PowerShell 5.1 preflight for the packaged acceptance lane.

QA-only. This tool is never imported by the product and never wraps, copies or
patches the product helper. It runs the exact absolute Windows PowerShell 5.1
executable the product uses, with the environment a packaged app and its
generated helper inherit, and records:

  * PSVersion, PSEdition, $PSHOME and the actual process executable,
  * the original Get-Command Get-FileHash outcome (type/module/version),
  * the exact error when Get-FileHash is missing or cannot hash, and
  * SHA-256 of the frozen and staged 0.9.13 envelope paths.

If the inherited environment is contaminated by GitHub's pwsh module path, the
same probe runs again with an ordinary Windows Desktop module path. The report
records both runs. The caller may then set only that verified module path for
the product process tree; the harness keeps its own pwsh environment. No TLS or
signature verification is touched.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PROBE = r"""
$ErrorActionPreference = 'Continue'
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$result = [ordered]@{
  ps_version = $PSVersionTable.PSVersion.ToString()
  ps_edition = [string]$PSVersionTable.PSEdition
  pshome = [string]$PSHOME
  exe = [string](Join-Path $PSHOME 'powershell.exe')
  process_path = ''
  module_path = [string]$env:PSModulePath
  command_present = $false
  hash_paths = @()
}
try { $result.process_path = [string](Get-Process -Id $PID).Path } catch { $result.process_path = '' }
try {
  $command = Get-Command Get-FileHash -ErrorAction Stop
  $result.command_present = $true
  $result.command_type = [string]$command.CommandType
  $result.command_module = [string]$command.ModuleName
  $result.command_version = [string]$command.Version
  $utility = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1'
  $result.utility_manifest = [string]$utility
  $result.utility_manifest_exists = [bool](Test-Path -LiteralPath $utility)
} catch {
  $result.command_error = [string]$_.Exception.Message
}
$listPath = [string]$env:CLIPPER_PS51_PATH_LIST
$paths = @()
if ($listPath -and (Test-Path -LiteralPath $listPath)) {
  try { $paths = @(Get-Content -LiteralPath $listPath) } catch { $paths = @() }
}
foreach ($item in $paths) {
  $p = [string]$item
  if (-not $p) { continue }
  $entry = [ordered]@{ path = $p; exists = [bool](Test-Path -LiteralPath $p) }
  if ($entry.exists) {
    try { $entry.bytes = [int64](Get-Item -LiteralPath $p -Force).Length } catch { $entry.bytes = -1 }
    try { $entry.sha256 = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() } catch { $entry.error = [string]$_.Exception.Message }
  }
  $result.hash_paths += $entry
}
$result | ConvertTo-Json -Depth 8 -Compress
"""


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def _system_root() -> Path:
    return Path(
        os.environ.get("SystemRoot")
        or os.environ.get("WINDIR")
        or r"C:\Windows"
    )


def resolve_powershell() -> Path:
    """Resolve the absolute system Windows PowerShell 5.1 host, never a PATH hit."""

    if os.name != "nt":
        raise RuntimeError("Windows PowerShell 5.1 is Windows-only")
    root = _system_root()
    candidates = (
        root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe",
        root / "Sysnative" / "WindowsPowerShell" / "v1.0" / "powershell.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise RuntimeError(
        "Windows PowerShell 5.1 (powershell.exe) was not found at an absolute "
        "system path; tried "
        + ", ".join(str(item) for item in candidates)
    )


def assert_system_host(executable: Path) -> None:
    """Refuse anything that is not the expected in-box Windows PowerShell host."""

    root = _system_root()
    expected = {
        (root / "System32" / "WindowsPowerShell" / "v1.0").resolve(),
        (root / "Sysnative" / "WindowsPowerShell" / "v1.0").resolve(),
    }
    if executable.parent.resolve() not in expected:
        raise RuntimeError(
            f"refusing non-system Windows PowerShell host: {executable}"
        )


def clean_module_path(executable: Path) -> str:
    """The real in-box Desktop module root beside the verified executable."""

    modules = executable.parent / "Modules"
    manifest = (
        modules
        / "Microsoft.PowerShell.Utility"
        / "Microsoft.PowerShell.Utility.psd1"
    )
    if not manifest.is_file():
        raise RuntimeError(
            "Windows PowerShell built-in Utility manifest is missing: "
            f"{manifest}"
        )
    return str(modules)


def _env_get(env: dict[str, str], name: str) -> str:
    for key, value in env.items():
        if key.lower() == name.lower():
            return str(value)
    return ""


def _env_set(env: dict[str, str], name: str, value: str) -> None:
    for key in list(env):
        if key.lower() == name.lower():
            del env[key]
    env[name] = value


def _same_path(left: str, right: Path) -> bool:
    if not left:
        return False
    try:
        return os.path.normcase(os.path.abspath(left)) == os.path.normcase(
            os.path.abspath(str(right))
        )
    except (OSError, ValueError):
        return False


def _pwsh_module_path(path: str) -> bool:
    """True when a module path contains a PowerShell 7 / pwsh module root."""

    for part in str(path or "").split(";"):
        p = part.strip().lower().replace("/", "\\").rstrip("\\")
        if not p:
            continue
        if "\\powershell\\7\\modules" in p or p.endswith("\\powershell\\7"):
            return True
        if p.endswith("\\program files\\powershell\\modules"):
            return True
        if p.endswith("\\program files\\powershell"):
            return True
    return False


def _run_probe(
    executable: Path,
    env: dict[str, str],
    paths: list[str],
    timeout: int = 60,
) -> dict:
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", suffix=".txt", delete=False
    ) as handle:
        if paths:
            handle.write("\n".join(paths))
            handle.write("\n")
        list_path = handle.name
    child_env = dict(env)
    child_env["CLIPPER_PS51_PATH_LIST"] = list_path
    try:
        proc = subprocess.run(
            [
                str(executable),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                PROBE,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=child_env,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "exit": None,
            "timed_out": True,
            "stdout": "",
            "stderr": f"preflight timed out after {timeout}s",
            "info": {},
        }
    finally:
        try:
            os.unlink(list_path)
        except OSError:
            pass

    text = (proc.stdout or "").strip().lstrip("\ufeff")
    info: dict = {}
    parse_error = ""
    try:
        info = json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            candidate = line.strip()
            if candidate.startswith("{") and candidate.endswith("}"):
                try:
                    info = json.loads(candidate)
                    break
                except json.JSONDecodeError:
                    continue
        else:
            parse_error = "probe emitted no parseable JSON object"
    if not isinstance(info, dict):
        info = {}
        parse_error = parse_error or "probe JSON is not an object"
    return {
        "exit": proc.returncode,
        "timed_out": False,
        "stdout": proc.stdout or "",
        "stderr": proc.stderr or "",
        "parse_error": parse_error,
        "info": info,
    }


def _evaluate(
    executable: Path,
    probe: dict,
    expected_sha256: str,
    paths: list[str],
) -> dict:
    info = probe.get("info") or {}
    checks: dict[str, bool] = {
        "exit_zero": probe.get("exit") == 0,
        "json_parsed": bool(info),
        "ps_version_5_1": str(info.get("ps_version") or "").startswith("5.1."),
        "ps_edition_desktop": str(info.get("ps_edition") or "") == "Desktop",
        "pshome_matches": _same_path(str(info.get("pshome") or ""), executable.parent),
        "exe_matches": _same_path(
            str(info.get("process_path") or info.get("exe") or ""), executable
        ),
        "command_present": bool(info.get("command_present")),
        "command_module": str(info.get("command_module") or "").startswith(
            "Microsoft.PowerShell.Utility"
        ),
        "command_version": bool(info.get("command_version")),
        "utility_manifest": bool(info.get("utility_manifest_exists")),
        "module_path_not_pwsh": not _pwsh_module_path(
            str(info.get("module_path") or "")
        ),
    }
    hash_identity: dict[str, dict] = {}
    for entry in info.get("hash_paths") or []:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path") or "")
        if not path:
            continue
        exists = bool(entry.get("exists"))
        actual = str(entry.get("sha256") or "").lower()
        ok = (not exists) or (actual == expected_sha256.lower())
        checks["hash:" + path] = ok
        hash_identity[path] = {
            "exists": exists,
            "bytes": entry.get("bytes"),
            "sha256": actual,
            "expected_sha256": expected_sha256.lower(),
            "ok": ok,
            "error": entry.get("error"),
        }
    result = {
        "exit": probe.get("exit"),
        "timed_out": bool(probe.get("timed_out")),
        "stderr": str(probe.get("stderr") or ""),
        "parse_error": str(probe.get("parse_error") or ""),
        "checks": checks,
        "hash_identity": hash_identity,
        "info": info,
        "ok": all(checks.values()),
    }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--path", action="append", default=[])
    parser.add_argument("--executable", default="")
    parser.add_argument("--label", default="preflight")
    args = parser.parse_args(argv)

    expected = str(args.expected_sha256 or "").strip().lower()
    if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "expected SHA-256 must be 64 lowercase hex characters",
                }
            )
        )
        return 3

    try:
        executable = (
            Path(args.executable).resolve()
            if args.executable
            else resolve_powershell()
        )
        assert_system_host(executable)
        clean_path = clean_module_path(executable)
    except (OSError, RuntimeError) as exc:
        report = {
            "schema": 1,
            "kind": "windows-powershell-5.1-preflight",
            "label": args.label,
            "generated_at": _utc_now(),
            "ok": False,
            "error": str(exc),
        }
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 3

    paths = [str(item) for item in args.path if str(item)]
    inherited_env = dict(os.environ)
    inherited_module_path = _env_get(inherited_env, "PSModulePath")
    clean_env = dict(inherited_env)
    _env_set(clean_env, "PSModulePath", clean_path)

    original_probe = _run_probe(executable, inherited_env, paths)
    original = _evaluate(executable, original_probe, expected, paths)

    clean_probe = _run_probe(executable, clean_env, paths)
    clean = _evaluate(executable, clean_probe, expected, paths)
    clean_usable = bool(clean["ok"]) and not _pwsh_module_path(
        str((clean.get("info") or {}).get("module_path") or "")
    )

    contaminated = _pwsh_module_path(inherited_module_path)
    corrected = (not original["ok"]) and clean_usable
    ok = bool(original["ok"]) or corrected
    if original["ok"]:
        reason = "original-clean"
    elif contaminated:
        reason = "pwsh-module-path"
    elif corrected:
        reason = "original-unusable"
    else:
        reason = "no-usable-windows-powershell"

    selected = original if original["ok"] else clean
    hash_identity = selected.get("hash_identity") or {}
    report = {
        "schema": 1,
        "kind": "windows-powershell-5.1-preflight",
        "label": args.label,
        "generated_at": _utc_now(),
        "executable": str(executable),
        "expected_system_host": str(executable),
        "paths": paths,
        "expected_envelope_sha256": expected,
        "inherited_psmodulepath": inherited_module_path,
        "pwsh_module_path_detected": contaminated,
        "illegal_product_environment": contaminated or (not original["ok"]),
        "original": original,
        "clean": {
            "configured_module_path": clean_path,
            "probe": clean,
        },
        "clean_ok": clean_usable,
        "corrected": corrected,
        "reason": reason,
        "hash_identity": hash_identity,
        "ok": ok,
        "hygiene": {
            "product_files_edited": False,
            "product_wrapper_or_shim": False,
            "tls_bypass": False,
            "signature_bypass": False,
            "note": (
                "one absolute in-box powershell.exe; only PSModulePath may be "
                "scoped for the product process tree; no product file, wrapper, "
                "shim, TLS or signature behavior is changed"
            ),
        },
    }
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "ok": ok,
                "reason": reason,
                "corrected": corrected,
                "executable": str(executable),
                "original": {
                    "ok": original["ok"],
                    "module_path": (original.get("info") or {}).get("module_path"),
                    "command_present": (original.get("info") or {}).get(
                        "command_present"
                    ),
                    "command_error": (original.get("info") or {}).get(
                        "command_error"
                    ),
                    "hash_identity": original.get("hash_identity"),
                },
                "clean": {
                    "ok": clean_usable,
                    "module_path": (clean.get("info") or {}).get("module_path"),
                    "command_type": (clean.get("info") or {}).get("command_type"),
                    "command_module": (clean.get("info") or {}).get(
                        "command_module"
                    ),
                    "command_version": (clean.get("info") or {}).get(
                        "command_version"
                    ),
                    "hash_identity": clean.get("hash_identity"),
                },
            }
        )
    )
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
