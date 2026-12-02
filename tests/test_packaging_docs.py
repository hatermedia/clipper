from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"

FFMPEG_NAMES = ("ffmpeg.exe", "ffprobe.exe")
WHISPER_PINS = {
    "config.json": (
        2227,
        "f3bc3821e9fc76a27bae538e11ae5b677dcdd352b4600429ce7951d398569aeb",
    ),
    "model.bin": (
        145216508,
        "2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef",
    ),
    "tokenizer.json": (
        2128466,
        "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
    ),
    "vocabulary.txt": (
        422309,
        "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
    ),
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _step_run(workflow: str, step_name: str) -> str:
    """Return the dedented `run: |` body of a workflow step (no YAML dep)."""

    marker = f"- name: {step_name}"
    start = workflow.index(marker)
    run = workflow.index("run: |", start)
    body_start = workflow.index("\n", run) + 1
    body: list[str] = []
    for line in workflow[body_start:].splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        body.append(line[10:] if line.startswith(" " * 10) else "")
    return "\n".join(body)


def _extract_powershell_function(script: str, name: str) -> str:
    """Return the source of a top-level `function <name> { ... }` block."""

    start = script.index(f"function {name}(")
    depth = 0
    for offset, char in enumerate(script[start:], start):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return script[start : offset + 1]
    raise AssertionError(f"unbalanced braces in function {name}")


def _load_whisper_module():
    spec = importlib.util.spec_from_file_location(
        "prepare_whisper_model", PACKAGING / "prepare_whisper_model.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_installer_readme_describes_the_bundled_runtime() -> None:
    text = (ROOT / "packaging" / "PORTABLE_DESKTOP_README.txt").read_text(
        encoding="utf-8"
    )
    assert "Clipper __CLIPPER_VERSION__ - Windows x64" in text
    assert "llama.cpp" in text
    assert "Ollama is not required" in text
    assert "Install Ollama" not in text
    assert "Connect local server..." in text
    assert "551.61" in text
    assert "CPU-only" in text
    assert "749,426,307" in text
    assert "2,049,471,328" in text
    assert "6,121,827,584" in text
    assert "7,556,499,296" in text


def test_public_installation_docs_do_not_require_ollama() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    website = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    models = (ROOT / "docs" / "AI_MODELS.md").read_text(encoding="utf-8")
    for text in (readme, website, models):
        assert "Install Ollama" not in text
        assert "llama.cpp" in text
        normalized = text.replace("**", "").lower()
        assert (
            "ollama is optional" in normalized
            or "ollama is not required" in normalized
        )
    assert "551.61" in readme
    assert "749 MB" in website
    assert "2,049,471,328" in models


def test_build_pipeline_substitutes_and_checks_the_readme_version() -> None:
    desktop = (ROOT / "packaging" / "build_desktop.ps1").read_text(
        encoding="utf-8"
    )
    installer = (ROOT / "packaging" / "build_installer.ps1").read_text(
        encoding="utf-8"
    )
    assert "__CLIPPER_VERSION__" in desktop
    assert "README.txt" in desktop
    assert '"README.txt"' in installer
    assert "README.txt does not contain the build version" in installer
    assert "__CLIPPER_VERSION__" in installer


def test_release_guard_uses_api_status_and_leaves_successful_runs_clean() -> None:
    workflow = _read(WORKFLOW)
    guard = _step_run(workflow, "Does the release already exist?")
    # The ambiguous command is gone; the status line from `gh api --include`
    # is the machine-readable signal, and only a 404 means "not there yet".
    assert "gh release view" not in guard
    assert "gh api --include" in guard
    assert r'^HTTP/\S+\s+(\d{3})' in guard
    assert "$status -eq 404" in guard
    assert "$status -eq 200" in guard
    # Repo visibility is probed first so a bad token (404 on private repos)
    # cannot be mistaken for a missing release.
    assert '"repos/$repo"' in guard
    assert "throw" in guard
    # The generated Actions pwsh script ends with `exit $LASTEXITCODE`, so the
    # successful branches must finish explicitly.
    found = guard.split("if ($code -eq 0 -and $status -eq 200)")[1]
    existing_branch, rest = found.split("if ($code -ne 0 -and $status -eq 404)")
    missing_branch = rest.split('Write-Host "Could not determine')[0]
    assert "exit 0" in existing_branch
    assert "exit 0" in missing_branch
    # Idempotency: missing release still sets only the exists output, and the
    # build steps stay gated on it.
    assert "exists=false" in guard
    assert "exists=true" in guard
    assert "steps.exists.outputs.exists == 'false'" in workflow


@pytest.mark.skipif(
    os.name != "nt",
    reason="the release guard runs under pwsh on Windows runners",
)
def test_release_guard_stubbed_gh(tmp_path: Path) -> None:
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("PowerShell is not available")

    workflow = _read(WORKFLOW)
    script = tmp_path / "guard.ps1"
    # Mirror GitHub's pwsh wrapper, which appends this line to every step.
    script.write_text(
        _step_run(workflow, "Does the release already exist?")
        + "\nif ((Test-Path variable:LASTEXITCODE)) { exit $LASTEXITCODE }\n",
        encoding="utf-8",
    )
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()

    def run(shim: str) -> tuple[subprocess.CompletedProcess[str], str]:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "gh.bat").write_text(shim, encoding="ascii")
        output = tmp_path / "github_output.txt"
        output.unlink(missing_ok=True)
        env = dict(os.environ)
        env.update(
            {
                "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
                "GITHUB_REPOSITORY": "hatermedia/clipper",
                "GITHUB_REF_NAME": "v1.2.3",
                "GITHUB_OUTPUT": str(output),
                "RUNNER_TEMP": str(runner_temp),
                "GH_TOKEN": "stub-token",
            }
        )
        proc = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        return proc, output.read_text(encoding="utf-8") if output.exists() else ""

    repo_ok = (
        'echo %* | findstr /C:"releases/tags" >nul\n'
        "if errorlevel 1 goto repo\n"
        "echo HTTP/2.0 200 OK\n"
        'echo {"tag_name":"v1.2.3","html_url":"https://example.invalid/r"}\n'
        "exit /b 0\n"
        ":repo\n"
        "echo HTTP/2.0 200 OK\n"
        'echo {"full_name":"hatermedia/clipper"}\n'
        "exit /b 0\n"
    )

    # Existing release: idempotent skip, still exits 0 despite gh's own code.
    existing = "@echo off\n" + repo_ok
    proc, output = run(existing)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "exists=true" in output

    # Missing release: 404 is the only accepted "not yet" signal.
    missing = (
        "@echo off\n"
        'echo %* | findstr /C:"releases/tags" >nul\n'
        "if errorlevel 1 goto repo\n"
        "echo HTTP/2.0 404 Not Found\n"
        "exit /b 1\n"
        ":repo\n"
        "echo HTTP/2.0 200 OK\n"
        'echo {"full_name":"hatermedia/clipper"}\n'
        "exit /b 0\n"
    )
    proc, output = run(missing)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "exists=false" in output

    # A server error on the releases call must fail the job.
    server_error = (
        "@echo off\n"
        'echo %* | findstr /C:"releases/tags" >nul\n'
        "if errorlevel 1 goto repo\n"
        "echo HTTP/2.0 500 Internal Server Error\n"
        "exit /b 1\n"
        ":repo\n"
        "echo HTTP/2.0 200 OK\n"
        'echo {"full_name":"hatermedia/clipper"}\n'
        "exit /b 0\n"
    )
    proc, output = run(server_error)
    assert proc.returncode != 0
    assert "exists=false" not in output

    # Auth failure on the repository probe (e.g. expired token -> 404 on a
    # private repo) must fail instead of being read as "no release".
    auth_error = "@echo off\necho HTTP/2.0 404 Not Found\nexit /b 1\n"
    proc, output = run(auth_error)
    assert proc.returncode != 0
    assert "exists=false" not in output

    # Network failure: gh produces no status line at all.
    network_error = (
        "@echo off\necho gh: could not connect to api.github.com 1>&2\n"
        "exit /b 1\n"
    )
    proc, output = run(network_error)
    assert proc.returncode != 0
    assert "exists=false" not in output


def test_release_ffmpeg_archive_is_pinned_before_extraction() -> None:
    workflow = _read(WORKFLOW)
    stage = _step_run(workflow, "Stage pinned FFmpeg binaries")

    # The rolling Gyan URL now serves a newer build, so the release must fetch a
    # versioned archive and authenticate it before extraction.
    assert "ffmpeg-release-essentials.zip" not in stage
    assert (
        "https://github.com/GyanD/codexffmpeg/releases/download/9.1/"
        "ffmpeg-9.1-essentials_build.zip"
    ) in stage
    digest = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"
    assert digest in stage
    assert stage.index(digest) < stage.index("Expand-Archive")
    assert "Get-FileHash" in stage
    assert "Refusing to extract an unverified build" in stage
    # The archive hash must not become a second authority for the executables:
    # the manifest stays the only place the ffmpeg/ffprobe bytes are pinned.
    assert digest not in _read(PACKAGING / "FFMPEG_SOURCE_MANIFEST.txt")


def test_ffmpeg_location_is_exported_for_tests_and_app() -> None:
    workflow = _read(WORKFLOW)
    verify = _step_run(workflow, "Verify pinned FFmpeg binaries")
    tests = _step_run(workflow, "Unit tests")

    # clipper.config.find_ffmpeg() honours CLIPPER_FFMPEG, so the release must
    # export it (from the hash-verified staging directory) instead of relying on
    # a runner preinstall. CLIPPER_FFMPEG_DIR alone is packaging-only.
    assert "CLIPPER_FFMPEG=$env:CLIPPER_FFMPEG_DIR" in verify
    assert "GITHUB_ENV" in verify
    assert verify.index("verify_ffmpeg.ps1") < verify.index("CLIPPER_FFMPEG=")
    # The end-to-end pipeline test is enabled on the runner; it generates its
    # own synthetic clip, so it needs the pinned FFmpeg and nothing else.
    assert "CLIPPER_E2E" in tests


def test_candidate_is_validated_before_publish() -> None:
    workflow = _read(WORKFLOW)

    # The validation step sits between the build and the publish, and only runs
    # when there is no existing release (same guard as every build step).
    build_at = workflow.index("- name: Build installer and portable zip")
    validate_at = workflow.index(
        "- name: Validate candidate installer (upgrade, smoke, uninstall)"
    )
    publish_at = workflow.index("- name: Publish release")
    assert build_at < validate_at < publish_at

    validate_header = workflow[validate_at:publish_at]
    assert "if: steps.exists.outputs.exists == 'false'" in validate_header

    validate = _step_run(
        workflow, "Validate candidate installer (upgrade, smoke, uninstall)"
    )
    # Checksums: both artifacts are compared with the same versioned sums, and
    # the parser is exact rather than "contains the hash somewhere".
    assert "SHA256SUMS-$version.txt" in validate
    assert "ClipperSetup-$version.exe" in validate
    assert "clipper-$version-windows-x64-native.zip" in validate
    assert "Get-FileHash" in validate
    assert "SHA-256 mismatch" in validate
    # v0.9.5 never published; v0.9.6 upgrades over the verified public v0.9.4
    # installer (existing release untouched), then checks 0.9.6 itself.
    assert (
        "6bd1d8c9ab0f5e3ab9113c48f7bf19477d1d7bb8c5f0ad9d157a2720eb85fce1" in validate
    )
    assert "'0.9.6' = @{" in validate
    assert "Tag = 'v0.9.4'" in validate
    assert "Version = '0.9.4'" in validate
    # Only the unpublished 0.9.5 key was moved; no other version gets a
    # predecessor and no old public release is republished.
    assert "'0.9.5' = @{" not in validate
    assert "Assert-InstalledVersion $version \"candidate installer $version\" $head" in validate
    # The predecessor is downloaded from the public release at a versioned URL.
    assert "https://github.com/hatermedia/clipper/releases/download/" in validate
    assert "ClipperSetup-$oldVersion.exe" in validate
    # Previous bytes are authenticated before execution.
    assert validate.index("Refusing to execute it") < validate.index(
        "Invoke-SilentInstaller $oldSetup"
    )
    # Real installation, GUI smoke test and uninstall all use checked codes.
    assert "Start-Process -FilePath $Path -ArgumentList '/S' -PassThru" in validate
    assert "--smoke-test" in validate
    assert "QT_QPA_PLATFORM = 'offscreen'" in validate
    assert "ExitCode -ne 0" in validate
    assert "Uninstall.exe" in validate and "'/S'" in validate
    assert "did not remove" in validate
    # BUILD_INFO is compared with the real commit, not an annotated tag object.
    assert "git -C $env:GITHUB_WORKSPACE rev-parse HEAD" in validate
    assert "BUILD_INFO.txt commit does not match" in validate
    # Both the installed and the portable BUILD_INFO checks go through the
    # CRLF-safe line-equality helper; the .NET multiline regex was broken for
    # Windows line endings.
    assert "Test-BuildInfoLine" in validate
    assert "-notmatch \"(?m)^Clipper" not in validate
    assert "-notmatch \"(?m)^Commit: " not in validate
    assert "Get-Content $buildInfo -Raw" not in validate
    assert "Get-Content $portableBuild -Raw" not in validate
    # Portable zip is exercised when practical.
    assert "ExtractToDirectory" in validate
    # The smoke test proves the bundled FFmpeg lookup by clearing the job's
    # CLIPPER_FFMPEG only for its own scope, then restoring it.
    assert "Remove-Item Env:\\CLIPPER_FFMPEG" in validate
    assert "CLIPPER_FFMPEG cleared" in validate
    # A non-pristine runner fails the fresh-install path instead of deleting.
    assert "Refusing to delete it" in validate
    # The uninstall launcher timeout is handled explicitly, not trusted.
    assert "verifying removal state instead" in validate


def test_validate_step_checks_build_info_with_crlf_text(tmp_path: Path) -> None:
    """The BUILD_INFO helper must accept real Windows CRLF bytes.

    A .NET multiline `$` anchor does not match in front of "\\r", so
    `(?m)^Clipper 0\\.9\\.4$` is FALSE for the bytes the installer writes. This
    pins the line-equality helper against a synthetic CRLF fixture - no
    installer and no build are involved.
    """
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("PowerShell is not available")

    workflow = _read(WORKFLOW)
    validate = _step_run(
        workflow, "Validate candidate installer (upgrade, smoke, uninstall)"
    )
    helper = _extract_powershell_function(validate, "Test-BuildInfoLine")

    commit = "0123456789abcdef0123456789abcdef01234567"
    # The version string here is arbitrary: this exercises line-ending handling,
    # not any particular release's predecessor mapping.
    lines = [
        "Clipper 0.9.5",
        f"Commit: {commit}",
        "Build date: 2026-12-02T00:00:00+00:00",
        "Build platform: Windows-2025Server-10.0.26100-SP0",
        "Build type: native",
        "Python: 3.13.7",
        "PyInstaller: 6.22.3",
        "PySide6: 6.12.0",
    ]
    build_info = tmp_path / "BUILD_INFO.txt"
    build_info.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))

    # Sanity: the shipped bytes really do defeat the naive regex, so this
    # regression would fail against the previous implementation.
    naive = r"(?m)^Clipper 0\.9\.5$"
    naive_ok = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-Command",
            f"$t = [IO.File]::ReadAllText('{build_info}'); "
            f"exit ([int](-not ($t -match '{naive}')))",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert naive_ok.returncode != 0, "expected the CRLF fixture to defeat the regex"

    script = tmp_path / "helper.ps1"
    script.write_text(
        helper + "\n"
        + "\n".join(
            [
                f"$path = '{build_info}'",
                "if (-not (Test-BuildInfoLine $path 'Clipper 0.9.5')) { exit 1 }",
                f"if (-not (Test-BuildInfoLine $path 'Commit: {commit}')) {{ exit 2 }}",
                "if (Test-BuildInfoLine $path 'Clipper 0.9.5 ') { exit 3 }",
                "if (Test-BuildInfoLine $path 'Clipper 0.9') { exit 4 }",
                "if (Test-BuildInfoLine $path 'Commit: deadbeef') { exit 5 }",
                "if (Test-BuildInfoLine (Join-Path $env:TEMP 'clipper-missing-build-info.txt') 'Clipper 0.9.5') { exit 6 }",
                "Write-Host 'helper ok'",
                "exit 0",
            ]
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "helper ok" in proc.stdout


def test_validate_step_clears_ffmpeg_env_for_smoke_only() -> None:
    workflow = _read(WORKFLOW)
    validate = _step_run(
        workflow, "Validate candidate installer (upgrade, smoke, uninstall)"
    )
    smoke = _extract_powershell_function(validate, "Invoke-SmokeTest")
    # The smoke scope must clear the job-wide override so the frozen payload's
    # own bin\ffmpeg.exe is what gets exercised, then restore it in `finally`.
    assert "Remove-Item Env:\\CLIPPER_FFMPEG" in smoke
    assert "finally" in smoke
    assert "$env:CLIPPER_FFMPEG = $savedFfmpeg" in smoke
    # The source suite keeps the pinned location exported by the job.
    assert "Remove-Item Env:\\CLIPPER_FFMPEG" not in _step_run(workflow, "Unit tests")


def test_publish_verifies_the_preexisting_tag() -> None:
    workflow = _read(WORKFLOW)
    publish = _step_run(workflow, "Publish release")
    # The tag is pushed through the mirror before this run, so publishing must
    # never create one implicitly.
    assert "'--verify-tag'" in publish
    assert "--latest" in publish
    assert "'release', 'create', $tag" in publish


def test_ffmpeg_binary_pins_are_shared_and_consistent() -> None:
    workflow = _read(WORKFLOW)
    desktop = _read(PACKAGING / "build_desktop.ps1")
    portable = _read(PACKAGING / "build_windows.ps1")
    manifest = _read(PACKAGING / "FFMPEG_SOURCE_MANIFEST.txt")
    verifier = _read(PACKAGING / "verify_ffmpeg.ps1")

    # The published manifest is the single pin authority: both executables are
    # recorded there, in the "name SHA-256:" form the verifier consumes.
    recorded = dict(
        re.findall(
            r"(?m)^[ \t]*((?:ffmpeg|ffprobe)\.exe)[ \t]+SHA-256:[ \t]*\r?\n"
            r"[ \t]*([0-9A-Fa-f]{64})[ \t]*$",
            manifest,
        )
    )
    assert sorted(recorded) == sorted(FFMPEG_NAMES)
    # No duplicated pin tables in the workflow or the build scripts: these
    # digests only exist in the manifest (verified live by the next test).
    for text in (workflow, desktop, portable, verifier):
        lowered = text.lower()
        for digest in recorded.values():
            assert digest.lower() not in lowered
    # The verifier reads the manifest, hashes what it finds and fails closed.
    assert "FFMPEG_SOURCE_MANIFEST.txt" in verifier
    assert "Get-FileHash" in verifier
    assert "SHA-256 mismatch" in verifier
    assert "ffprobe.exe" in verifier
    # The workflow stages from the manifest, then authenticates the staged
    # pair with the shared script (no Python required).
    assert r".\packaging\verify_ffmpeg.ps1" in workflow
    assert "FFMPEG_SOURCE_MANIFEST.txt" in workflow
    for script in (desktop, portable):
        assert "verify_ffmpeg.ps1" in script
        assert "-BinDir" in script
    # Verification happens before the long PyInstaller run.
    run_marker = "& $Python -m PyInstaller"
    assert desktop.index("verify_ffmpeg.ps1") < desktop.index(run_marker)
    assert portable.index("verify_ffmpeg.ps1") < portable.index(run_marker)
    # The license obligation is unchanged: FFmpeg stays GPLv3 in the notices.
    notice = _read(PACKAGING / "FFMPEG_NOTICE.txt")
    assert "GNU GPL version 3" in notice
    assert "74e4393595" in notice


@pytest.mark.skipif(
    os.name != "nt",
    reason="the packaging scripts run under Windows PowerShell",
)
def test_ffmpeg_verifier_accepts_the_pinned_pair_and_rejects_tampering(
    tmp_path: Path,
) -> None:
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("PowerShell is not available")

    pinned = tmp_path / "pinned"
    pinned.mkdir()
    digests: dict[str, str] = {}
    for name in FFMPEG_NAMES:
        payload = f"pinned-{name}".encode()
        (pinned / name).write_bytes(payload)
        digests[name] = hashlib.sha256(payload).hexdigest()
    manifest = tmp_path / "manifest.txt"
    manifest.write_text(
        "Bundled binary\n--------------\n"
        + "".join(
            f"{name} SHA-256:\n{digest.upper()}\n" for name, digest in digests.items()
        ),
        encoding="ascii",
    )

    def run(bin_dir: Path, manifest_path: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(PACKAGING / "verify_ffmpeg.ps1"),
                "-BinDir",
                str(bin_dir),
                "-Manifest",
                str(manifest_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    ok = run(pinned, manifest)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    for name, digest in digests.items():
        assert digest in ok.stdout.lower()

    # Same size, different bytes: the pair must be rejected.
    victim = pinned / "ffprobe.exe"
    payload = bytearray(victim.read_bytes())
    payload[0] ^= 0xFF
    victim.write_bytes(bytes(payload))
    tampered = run(pinned, manifest)
    assert tampered.returncode != 0
    assert "SHA-256 mismatch" in tampered.stdout + tampered.stderr

    # A manifest without a pin for either executable is itself an error.
    partial = tmp_path / "partial.txt"
    partial.write_text(
        f"ffmpeg.exe SHA-256:\n{digests['ffmpeg.exe'].upper()}\n", encoding="ascii"
    )
    missing_pin = run(pinned, partial)
    assert missing_pin.returncode != 0
    assert "no 'SHA-256:' pin for ffprobe.exe" in (
        missing_pin.stdout + missing_pin.stderr
    )


def test_whisper_model_pins_are_exact_content_hashes() -> None:
    module = _load_whisper_module()
    assert module.MODEL_REPO == "Systran/faster-whisper-base.en"
    assert module.MODEL_REVISION == "3d3d5dee26484f91867d81cb899cfcf72b96be6c"
    assert dict(module.MODEL_FILES) == WHISPER_PINS
    # The cache lookup prefers the pinned revision directory.
    source = _read(PACKAGING / "prepare_whisper_model.py")
    assert "verify(candidate)" in source
    assert "path.name != MODEL_REVISION" in source


def test_whisper_verifier_hashes_content_not_just_size(tmp_path: Path) -> None:
    module = _load_whisper_module()
    pins: dict[str, tuple[int, str]] = {}
    for name in WHISPER_PINS:
        payload = f"pinned-{name}".encode()
        (tmp_path / name).write_bytes(payload)
        pins[name] = (len(payload), hashlib.sha256(payload).hexdigest())
    # Point the module at the fixtures so the check runs offline.
    module.MODEL_FILES = pins
    assert module.verify(tmp_path) == []

    # Same byte length, different content: only a real hash check catches it.
    victim = tmp_path / "model.bin"
    payload = bytearray(victim.read_bytes())
    payload[0] ^= 0xFF
    victim.write_bytes(bytes(payload))
    assert len(victim.read_bytes()) == pins["model.bin"][0]
    problems = module.verify(tmp_path)
    assert problems and "model.bin" in problems[0]
    assert "SHA-256" in problems[0]

    # A missing file is reported as missing, not as a hash mismatch.
    (tmp_path / "config.json").unlink()
    problems = module.verify(tmp_path)
    assert any("config.json: missing" in problem for problem in problems)
