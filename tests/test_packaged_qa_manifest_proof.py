"""Regression proof for the packaged-QA uninstall manifest check.

The packaged harness used to do ``$manifest.files`` although ``$manifest`` is a
path string. Piping ``$null`` through ``ForEach-Object`` produced one empty path,
``Join-Path $InstallDir ''`` pointed back at the install root, and a successful
uninstall was reported as leaving a payload-managed file behind.

These tests are synthetic and use temporary trees only. They execute the real
``Get-ManifestLeftovers`` function extracted from
``.github/release/qa-packaged/run.ps1`` under every available PowerShell engine
(Windows PowerShell 5.1 and, when installed, PowerShell 7). No installer, app,
activation path, UI, network, key, or release artifact is touched.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
HARNESS = REPO_ROOT / ".github" / "release" / "qa-packaged" / "run.ps1"


def _load_manifest_tools() -> ModuleType:
    """Load the exact worktree manifest module, not an installed copy."""

    path = REPO_ROOT / "src" / "clipper" / "update_manifest.py"
    spec = importlib.util.spec_from_file_location("_qa_manifest_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MANIFEST_TOOLS = _load_manifest_tools()


def _discover_engines() -> list[str]:
    # The packaged QA harness is a Windows-only product path: it uses
    # backslash Join-Path semantics, Get-FileHash and the Windows install tree.
    # A Linux runner may ship pwsh, but it cannot exercise this function.
    if sys.platform != "win32":
        return []
    seen: set[str] = set()
    engines: list[str] = []
    for name in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
        found = shutil.which(name)
        if not found:
            continue
        key = os.path.normcase(os.path.abspath(found))
        if key in seen:
            continue
        seen.add(key)
        engines.append(found)
    return engines


ENGINE_PARAMS = [
    pytest.param(engine, id=Path(engine).stem)
    for engine in _discover_engines()
] or [
    pytest.param(
        None,
        id="no-powershell",
        marks=pytest.mark.skip(reason="No Windows PowerShell or PowerShell 7 engine is available."),
    )
]


def _ps_quote(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _make_tree(root: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        target = root / Path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def _write_manifest(path: Path, manifest: dict) -> tuple[Path, str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = MANIFEST_TOOLS.canonical_manifest_bytes(manifest)
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


PROBE_TEMPLATE = """$ErrorActionPreference = 'Stop'
function Assert-True([bool]$Condition, [string]$Message) { if (-not $Condition) { throw $Message } }
function Assert-Hex64([string]$Value, [string]$Label) { if ($Value -cnotmatch '^[0-9a-f]{64}$') { throw "$Label must be 64 lowercase hex characters." } }
$script:Python = __PYTHON__
$script:RepoRoot = __REPO_ROOT__
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(__HARNESS__, [ref]$tokens, [ref]$errors)
if ($errors.Count -gt 0) { throw ('run.ps1 parse errors: ' + (@($errors | ForEach-Object { $_.Message }) -join '; ')) }
$functionAst = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-ManifestLeftovers' }, $true)
if ($null -eq $functionAst) { throw 'Get-ManifestLeftovers is missing from run.ps1' }
Invoke-Expression $functionAst.Extent.Text
try {
    $leftovers = @(Get-ManifestLeftovers -ManifestPath __MANIFEST__ -ExpectedSha256 __DIGEST__ -ExpectedVersion __VERSION__ -Root __ROOT__)
    $payload = [ordered]@{ ok = $true; leftovers = @($leftovers) }
}
catch {
    $payload = [ordered]@{ ok = $false; error = [string]$_.Exception.Message }
}
[IO.File]::WriteAllText(__RESULT__, ($payload | ConvertTo-Json -Compress), (New-Object System.Text.UTF8Encoding($false)))
"""


def _run_probe(
    engine: str,
    case_dir: Path,
    manifest_path: Path,
    digest: str,
    version: str,
    root: Path,
) -> dict:
    case_dir.mkdir(parents=True, exist_ok=True)
    result_path = case_dir / "result.json"
    probe_path = case_dir / "probe.ps1"
    script = (
        PROBE_TEMPLATE.replace("__PYTHON__", _ps_quote(sys.executable))
        .replace("__REPO_ROOT__", _ps_quote(REPO_ROOT))
        .replace("__HARNESS__", _ps_quote(HARNESS))
        .replace("__MANIFEST__", _ps_quote(manifest_path))
        .replace("__DIGEST__", _ps_quote(digest))
        .replace("__VERSION__", _ps_quote(version))
        .replace("__ROOT__", _ps_quote(root))
        .replace("__RESULT__", _ps_quote(result_path))
    )
    probe_path.write_text(script, encoding="utf-8")
    completed = subprocess.run(
        [
            engine,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(probe_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert result_path.is_file(), (
        f"{engine} probe wrote no result.\n"
        f"exit={completed.returncode}\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    )
    return json.loads(result_path.read_text(encoding="utf-8"))


def _valid_manifest(tmp_path: Path) -> tuple[Path, str]:
    tree = _make_tree(
        tmp_path / "tree",
        {
            "Clipper.exe": "managed executable",
            "bin/helper.dll": "managed helper",
            "Uninstall.exe": "installer generated",
        },
    )
    manifest = MANIFEST_TOOLS.build_manifest(tree, "9.9.9")
    return _write_manifest(tmp_path / "ClipperManifest-9.9.9.json", manifest)


def test_harness_no_longer_treats_the_manifest_path_as_parsed_data() -> None:
    text = HARNESS.read_text(encoding="utf-8")
    assert "$manifest.files" not in text
    assert "Get-ManifestLeftovers -ManifestPath $manifest" in text
    assert "-ExpectedSha256 $script:TargetManifestSha256" in text
    assert "-ExpectedVersion $Version" in text
    assert "-Root $script:InstallDir" in text
    assert "load_manifest_bytes" in text
    assert "manifest_digest" in text


@pytest.mark.parametrize("engine", ENGINE_PARAMS)
def test_path_string_distinguishes_managed_leftovers_from_sentinels(
    engine: str, tmp_path: Path
) -> None:
    manifest_path, digest = _valid_manifest(tmp_path)
    root = tmp_path / "install"
    root.mkdir()
    # An unrelated user file and the single installer-generated file must not be
    # mistaken for a payload-managed leftover.
    (root / "keep-me.txt").write_text("unrelated user sentinel\n", encoding="utf-8")
    (root / "Uninstall.exe").write_text("installer generated\n", encoding="utf-8")

    clean = _run_probe(engine, tmp_path / "clean", manifest_path, digest, "9.9.9", root)
    assert clean["ok"] is True, clean
    assert clean["leftovers"] == []

    # A true managed file left behind must be reported by its manifest-relative
    # forward-slash path, not silently ignored. Uninstall.exe stays excluded.
    (root / "bin").mkdir()
    (root / "bin" / "helper.dll").write_text("managed helper\n", encoding="utf-8")
    (root / "Clipper.exe").write_text("managed executable\n", encoding="utf-8")
    leftover = _run_probe(engine, tmp_path / "leftover", manifest_path, digest, "9.9.9", root)
    assert leftover["ok"] is True, leftover
    assert leftover["leftovers"] == ["Clipper.exe", "bin/helper.dll"]


@pytest.mark.parametrize("engine", ENGINE_PARAMS)
def test_single_managed_file_is_still_reported(engine: str, tmp_path: Path) -> None:
    tree = _make_tree(tmp_path / "tree", {"only.dll": "single managed file"})
    manifest = MANIFEST_TOOLS.build_manifest(tree, "9.9.9")
    manifest_path, digest = _write_manifest(tmp_path / "single.json", manifest)
    root = tmp_path / "install"
    root.mkdir()
    (root / "only.dll").write_text("single managed file\n", encoding="utf-8")
    result = _run_probe(engine, tmp_path / "case", manifest_path, digest, "9.9.9", root)
    assert result["ok"] is True, result
    assert result["leftovers"] == ["only.dll"]


@pytest.mark.parametrize("engine", ENGINE_PARAMS)
def test_unicode_managed_path_round_trips(engine: str, tmp_path: Path) -> None:
    tree = _make_tree(
        tmp_path / "tree",
        {
            "Clipper.exe": "managed executable",
            "bin/功能.dll": "managed unicode helper",
        },
    )
    manifest = MANIFEST_TOOLS.build_manifest(tree, "9.9.9")
    manifest_path, digest = _write_manifest(tmp_path / "unicode.json", manifest)
    root = tmp_path / "install"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "功能.dll").write_text("managed unicode helper\n", encoding="utf-8")
    result = _run_probe(engine, tmp_path / "case", manifest_path, digest, "9.9.9", root)
    assert result["ok"] is True, result
    assert result["leftovers"] == ["bin/功能.dll"]


@pytest.mark.parametrize("engine", ENGINE_PARAMS)
def test_empty_manifest_fails_actionably(engine: str, tmp_path: Path) -> None:
    manifest_path, digest = _write_manifest(
        tmp_path / "empty.json",
        {
            "schema": 1,
            "product": "Clipper",
            "version": "9.9.9",
            "file_count": 0,
            "total_bytes": 0,
            "files": [],
        },
    )
    root = tmp_path / "install"
    root.mkdir()
    result = _run_probe(engine, tmp_path / "case", manifest_path, digest, "9.9.9", root)
    assert result["ok"] is False, result
    assert "empty" in result["error"].lower()


@pytest.mark.parametrize("engine", ENGINE_PARAMS)
def test_manifest_for_another_version_fails_actionably(engine: str, tmp_path: Path) -> None:
    tree = _make_tree(tmp_path / "tree", {"Clipper.exe": "managed"})
    manifest = MANIFEST_TOOLS.build_manifest(tree, "9.9.8")
    manifest_path, digest = _write_manifest(tmp_path / "other-version.json", manifest)
    root = tmp_path / "install"
    root.mkdir()
    result = _run_probe(engine, tmp_path / "case", manifest_path, digest, "9.9.9", root)
    assert result["ok"] is False, result
    assert "version" in result["error"].lower()


@pytest.mark.parametrize("engine", ENGINE_PARAMS)
def test_manifest_with_traversal_path_fails_actionably(engine: str, tmp_path: Path) -> None:
    manifest_path, digest = _write_manifest(
        tmp_path / "traversal.json",
        {
            "schema": 1,
            "product": "Clipper",
            "version": "9.9.9",
            "file_count": 1,
            "total_bytes": 1,
            "files": [
                {
                    "path": "../evil.txt",
                    "size": 1,
                    "sha256": "0" * 64,
                }
            ],
        },
    )
    root = tmp_path / "install"
    root.mkdir()
    result = _run_probe(engine, tmp_path / "case", manifest_path, digest, "9.9.9", root)
    assert result["ok"] is False, result
    assert "traversal" in result["error"].lower()


@pytest.mark.parametrize("engine", ENGINE_PARAMS)
def test_manifest_changed_after_authentication_fails_actionably(
    engine: str, tmp_path: Path
) -> None:
    manifest_path, _digest = _valid_manifest(tmp_path)
    root = tmp_path / "install"
    root.mkdir()
    result = _run_probe(engine, tmp_path / "case", manifest_path, "0" * 64, "9.9.9", root)
    assert result["ok"] is False, result
    assert "changed after authentication" in result["error"].lower()


@pytest.mark.parametrize("engine", ENGINE_PARAMS)
def test_manifest_with_unsupported_schema_fails_actionably(
    engine: str, tmp_path: Path
) -> None:
    manifest_path, digest = _write_manifest(
        tmp_path / "schema.json",
        {
            "schema": 2,
            "product": "Clipper",
            "version": "9.9.9",
            "file_count": 0,
            "total_bytes": 0,
            "files": [],
        },
    )
    root = tmp_path / "install"
    root.mkdir()
    result = _run_probe(engine, tmp_path / "case", manifest_path, digest, "9.9.9", root)
    assert result["ok"] is False, result
    assert "schema" in result["error"].lower()
