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


def test_installer_readme_describes_the_on_demand_runtime() -> None:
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
                # The validated tag is exported by the request step; the guard
                # must consume that value rather than the event ref name.
                "RELEASE_TAG": "v1.2.3",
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
    candidate_check = (
        'Assert-InstalledVersion $version "candidate installer $version" $head'
    )
    assert candidate_check in validate
    # The predecessor is downloaded through the authenticated GitHub CLI
    # (Go TLS) rather than curl/Schannel, pinned by repository, tag and asset
    # name, and its bytes are still authenticated before execution.
    assert "gh release download" in validate
    assert "$previous.Tag" in validate
    assert "'hatermedia/clipper'" in validate
    assert "ClipperSetup-$oldVersion.exe" in validate
    assert "--pattern" in validate
    # gh must never overwrite or delete anything on the release side here.
    assert "--clobber" not in validate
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
    # Publishing must never overwrite an existing release or asset.
    assert "--clobber" not in publish
    # A manual recovery re-reads the remote tag and refuses to publish if it no
    # longer points at the commit this run built. A tag push skips the extra
    # call because the trigger itself already guarantees it.
    assert "if ($env:EVENT_NAME -eq 'workflow_dispatch')" in publish
    assert "git ls-remote --tags" in publish
    assert "Refusing to publish" in publish
    assert publish.index("git ls-remote --tags") < publish.index("gh @ghArgs")


def test_workflow_declares_a_strict_manual_recovery_dispatch() -> None:
    workflow = _read(WORKFLOW)
    # Both the tag push and the recovery dispatch are triggers; the dispatch
    # requires an explicit tag and full commit and is otherwise untouched.
    assert "workflow_dispatch:" in workflow
    assert "tags: ['v*']" in workflow
    assert "description: 'Existing release tag to rebuild (vMAJOR.MINOR.PATCH)'" in workflow
    assert "description: 'Full 40-character commit SHA the tag must resolve to'" in workflow
    for name in ("tag", "commit"):
        block = workflow.split(f"      {name}:", 1)[1]
        assert "required: true" in block.split("type: string")[0]

    # A manual run is restricted to the default branch at job level and again
    # inside the pre-checkout validation.
    assert (
        "if: github.event_name != 'workflow_dispatch' || github.ref == 'refs/heads/main'"
        in workflow
    )
    request = _step_run(workflow, "Validate release request")
    assert "refs/heads/main" in request
    assert request.index("$ref -cne 'refs/heads/main'") < request.index("$env:INPUT_TAG")

    # Inputs are consumed as environment variables, never interpolated into the
    # script source (no `${{ ... }}` inside the run body).
    assert "${{" not in request
    for env_name in ("INPUT_TAG", "INPUT_COMMIT", "EVENT_REF", "EVENT_NAME"):
        assert f"{env_name}:" in workflow
        assert f"$env:{env_name}" in request

    # The tag syntax must match the version guard's expectation: exactly
    # vMAJOR.MINOR.PATCH, so `$tag -replace '^v',''` is a plain version.
    guard = _step_run(workflow, "Version guard")
    assert "$tag -replace '^v', ''" in guard
    assert r"^v[0-9]+\.[0-9]+\.[0-9]+\z" in request
    assert r"^[0-9a-fA-F]{40}\z" in request

    # Before checkout: the request step precedes the checkout action.
    assert workflow.index("- name: Validate release request") < workflow.index(
        "- name: Checkout"
    )
    checkout = workflow[
        workflow.index("- name: Checkout") : workflow.index(
            "- name: Verify checked-out release commit"
        )
    ]
    ref_line = checkout.split("ref:")[1].split("fetch-depth")[0]
    # A tag push must keep checkout's original default behaviour (the event's
    # pinned github.sha), not an explicit ref that could follow a moved tag.
    assert "github.event_name == 'workflow_dispatch'" in ref_line
    assert "format('refs/tags/{0}', steps.request.outputs.tag)" in ref_line
    assert "|| ''" in ref_line
    assert "ref: refs/tags/" not in checkout
    # A bare input can never select the checkout ref.
    assert "github.event.inputs" not in ref_line

    # The tag value used by the release must be the single validated value.
    assert workflow.count("$env:GITHUB_REF_NAME") == 0
    assert "$env:EVENT_REF_NAME" in request
    assert "RELEASE_TAG=$tag" in request
    assert "EVENT_REF_NAME: ${{ github.ref_name }}" in workflow
    # Every step that needs the release tag consumes the validated value.
    for step in (
        "Does the release already exist?",
        "Version guard",
        "Build installer and portable zip",
        "Validate candidate installer (upgrade, smoke, uninstall)",
        "Publish release",
    ):
        assert "$env:RELEASE_TAG" in _step_run(workflow, step), step


def test_manual_dispatch_is_isolated_in_concurrency() -> None:
    workflow = _read(WORKFLOW)
    doc_yaml = workflow.split("concurrency:", 1)[1].split("permissions:", 1)[0]
    assert "workflow_dispatch" in doc_yaml
    # The manual key cannot equal the tag-push key, so a recovery run never
    # joins the original stuck tag run's group...
    assert "release-manual-" in doc_yaml
    assert "format('release-{0}', github.ref)" in doc_yaml
    # ...while two manual runs for the same tag still serialise...
    assert "github.event.inputs.tag" in doc_yaml
    # ...and no release run is ever cancelled midway.
    assert "cancel-in-progress: false" in doc_yaml


def test_checkout_commit_is_verified_before_building() -> None:
    workflow = _read(WORKFLOW)
    verify = _step_run(workflow, "Verify checked-out release commit")
    request = _step_run(workflow, "Validate release request")

    # The exact tag ref is resolved and compared with HEAD, and the dispatched
    # commit must match HEAD as well.
    assert "git rev-parse HEAD" in verify
    assert "refs/tags/$tag" in verify
    assert "$head -cne $tagCommit" in verify
    assert "$head -cne $env:EXPECTED_COMMIT" in verify
    assert "EXPECTED_COMMIT" in workflow
    # The check can never be skipped: a missing local tag ref is re-fetched.
    assert "git fetch --depth 1 --no-tags origin" in verify
    assert "$fetchCode -ne 0" in verify
    assert verify.index("git fetch --depth 1 --no-tags origin") < verify.index(
        "git rev-parse \"refs/tags/$tag^{commit}\""
    )

    # Ordering: request -> checkout -> commit verification -> every build step.
    order = [
        workflow.index("- name: Validate release request"),
        workflow.index("- name: Checkout"),
        workflow.index("- name: Verify checked-out release commit"),
        workflow.index("- name: Does the release already exist?"),
        workflow.index("- name: Build installer and portable zip"),
        workflow.index("- name: Validate candidate installer (upgrade, smoke, uninstall)"),
        workflow.index("- name: Publish release"),
    ]
    assert order == sorted(order)

    # The published artifact provenance is the tag's commit, not main's; the
    # only commit the build records is HEAD, which was just verified.
    assert "GITHUB_SHA" in workflow
    build = _step_run(workflow, "Build installer and portable zip")
    assert "GITHUB_SHA" not in build
    assert "git rev-parse HEAD" in workflow


@pytest.mark.skipif(
    os.name != "nt",
    reason="the release request/checkout verification runs under pwsh on Windows",
)
def test_release_request_and_commit_checks_with_stubbed_git(tmp_path: Path) -> None:
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("PowerShell is not available")

    workflow = _read(WORKFLOW)
    commit = "3e531b2754aeede2b35900f9806727becae493e3"
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()

    def write_step(name: str) -> Path:
        script = tmp_path / f"{name}.ps1"
        # Mirror GitHub's pwsh wrapper, which appends this line to every step.
        script.write_text(
            _step_run(workflow, name)
            + "\nif ((Test-Path variable:LASTEXITCODE)) { exit $LASTEXITCODE }\n",
            encoding="utf-8",
        )
        return script

    def run(
        script: Path,
        env: dict[str, str],
        git_shim: str | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], str, str]:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(exist_ok=True)
        if git_shim is not None:
            (bin_dir / "git.bat").write_text(git_shim, encoding="ascii")
        output = tmp_path / "github_output.txt"
        env_file = tmp_path / "github_env.txt"
        output.unlink(missing_ok=True)
        env_file.unlink(missing_ok=True)
        full_env = dict(os.environ)
        full_env.update(
            {
                "PATH": str(bin_dir) + os.pathsep + full_env.get("PATH", ""),
                "GITHUB_OUTPUT": str(output),
                "GITHUB_ENV": str(env_file),
                "RUNNER_TEMP": str(runner_temp),
            }
        )
        full_env.update(env)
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
            env=full_env,
        )
        return (
            proc,
            output.read_text(encoding="utf-8") if output.exists() else "",
            env_file.read_text(encoding="utf-8") if env_file.exists() else "",
        )

    request = write_step("Validate release request")

    # Dispatch: from main, explicit tag + full commit is accepted and exported.
    proc, output, env_file = run(
        request,
        {
            "EVENT_NAME": "workflow_dispatch",
            "EVENT_REF": "refs/heads/main",
            "EVENT_REF_NAME": "main",
            "INPUT_TAG": "v0.9.6",
            "INPUT_COMMIT": commit.upper(),
        },
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "tag=v0.9.6" in output
    assert f"commit={commit}" in output
    assert "RELEASE_TAG=v0.9.6" in env_file

    # A tag push needs no commit input and still exports the validated tag.
    proc, output, env_file = run(
        request,
        {
            "EVENT_NAME": "push",
            "EVENT_REF": "refs/tags/v0.9.7",
            "EVENT_REF_NAME": "v0.9.7",
            "INPUT_TAG": "",
            "INPUT_COMMIT": "",
        },
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "tag=v0.9.7" in output
    assert "RELEASE_TAG=v0.9.7" in env_file

    failures = [
        # Dispatch from a non-default branch is refused.
        {
            "EVENT_NAME": "workflow_dispatch",
            "EVENT_REF": "refs/heads/release/0.9.0",
            "EVENT_REF_NAME": "release/0.9.0",
            "INPUT_TAG": "v0.9.6",
            "INPUT_COMMIT": commit,
        },
        # Loose tag syntax (prerelease-ish, missing patch, branch-like) refused.
        {
            "EVENT_NAME": "workflow_dispatch",
            "EVENT_REF": "refs/heads/main",
            "EVENT_REF_NAME": "main",
            "INPUT_TAG": "v0.9.6-rc1",
            "INPUT_COMMIT": commit,
        },
        {
            "EVENT_NAME": "workflow_dispatch",
            "EVENT_REF": "refs/heads/main",
            "EVENT_REF_NAME": "main",
            "INPUT_TAG": "main",
            "INPUT_COMMIT": commit,
        },
        # Short / non-hex commit refused.
        {
            "EVENT_NAME": "workflow_dispatch",
            "EVENT_REF": "refs/heads/main",
            "EVENT_REF_NAME": "main",
            "INPUT_TAG": "v0.9.6",
            "INPUT_COMMIT": commit[:12],
        },
        {
            "EVENT_NAME": "workflow_dispatch",
            "EVENT_REF": "refs/heads/main",
            "EVENT_REF_NAME": "main",
            "INPUT_TAG": "v0.9.6",
            "INPUT_COMMIT": "z" * 40,
        },
        # A newline cannot smuggle a second GITHUB_ENV line in: the anchors are
        # \z, not $, which .NET would satisfy in front of a trailing newline.
        {
            "EVENT_NAME": "workflow_dispatch",
            "EVENT_REF": "refs/heads/main",
            "EVENT_REF_NAME": "main",
            "INPUT_TAG": "v0.9.6\nSOMETHING=evil",
            "INPUT_COMMIT": commit,
        },
        {
            "EVENT_NAME": "workflow_dispatch",
            "EVENT_REF": "refs/heads/main",
            "EVENT_REF_NAME": "main",
            "INPUT_TAG": "v0.9.6\n",
            "INPUT_COMMIT": commit,
        },
        # The tag must be lowercase-v; operators' copies are case sensitive.
        {
            "EVENT_NAME": "workflow_dispatch",
            "EVENT_REF": "refs/heads/main",
            "EVENT_REF_NAME": "main",
            "INPUT_TAG": "V0.9.6",
            "INPUT_COMMIT": commit,
        },
        # Push events that are not tags are not releases.
        {
            "EVENT_NAME": "push",
            "EVENT_REF": "refs/heads/main",
            "EVENT_REF_NAME": "main",
            "INPUT_TAG": "",
            "INPUT_COMMIT": "",
        },
    ]
    for env in failures:
        proc, output, env_file = run(request, env)
        assert proc.returncode != 0, (env, proc.stdout, proc.stderr)
        assert "tag=" not in output
        assert "RELEASE_TAG=" not in env_file

    # --- Checked-out commit verification ---------------------------------
    verify = write_step("Verify checked-out release commit")
    tag = "v0.9.6"

    def git_shim(
        head: str, tag_commit: str, local_ref: bool = True, fetch_ok: bool = True
    ) -> str:
        marker = tmp_path / "fetched.marker"
        marker.unlink(missing_ok=True)
        return (
            "@echo off\n"
            'echo %* | findstr /C:"fetch" >nul\n'
            "if not errorlevel 1 (\n"
            + (f'  type nul > "{marker}"\n' if fetch_ok else "")
            + f"  exit /b {0 if fetch_ok else 1}\n"
            ")\n"
            'echo %* | findstr /C:"--verify" >nul\n'
            "if not errorlevel 1 (\n"
            + ("" if local_ref else f'  if exist "{marker}" goto have_ref\n  exit /b 1\n')
            + ":have_ref\n"
            f"  echo {tag_commit}\n"
            "  exit /b 0\n"
            ")\n"
            'echo %* | findstr /C:"commit}" >nul\n'
            "if not errorlevel 1 (\n"
            f"  echo {tag_commit}\n"
            "  exit /b 0\n"
            ")\n"
            'echo %* | findstr /C:"HEAD" >nul\n'
            "if not errorlevel 1 (\n"
            f"  echo {head}\n"
            "  exit /b 0\n"
            ")\n"
            "exit /b 1\n"
        )

    # Matching tag ref and expected commit is accepted.
    proc, _, _ = run(
        verify,
        {"RELEASE_TAG": tag, "EXPECTED_COMMIT": commit},
        git_shim=git_shim(commit, commit),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    # HEAD disagreeing with the local tag ref is refused.
    other = "1" * 40
    proc, _, _ = run(
        verify,
        {"RELEASE_TAG": tag, "EXPECTED_COMMIT": commit},
        git_shim=git_shim(other, commit),
    )
    assert proc.returncode != 0
    assert "is not the commit" in proc.stdout + proc.stderr

    # HEAD disagreeing with the dispatched commit is refused.
    proc, _, _ = run(
        verify,
        {"RELEASE_TAG": tag, "EXPECTED_COMMIT": commit},
        git_shim=git_shim(other, other),
    )
    assert proc.returncode != 0
    assert "does not match the dispatched commit" in proc.stdout + proc.stderr

    # A tag push (no expected commit) still requires HEAD == the tag's commit.
    proc, _, _ = run(
        verify,
        {"RELEASE_TAG": tag, "EXPECTED_COMMIT": ""},
        git_shim=git_shim(commit, commit),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    # If the checkout did not leave a local tag ref, it is re-fetched and the
    # same comparison still happens (the check is never skipped).
    proc, _, _ = run(
        verify,
        {"RELEASE_TAG": tag, "EXPECTED_COMMIT": commit},
        git_shim=git_shim(commit, commit, local_ref=False),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "fetching it explicitly" in proc.stdout

    # A failed re-fetch is fatal rather than a skipped verification.
    proc, _, _ = run(
        verify,
        {"RELEASE_TAG": tag, "EXPECTED_COMMIT": commit},
        git_shim=git_shim(commit, commit, local_ref=False, fetch_ok=False),
    )
    assert proc.returncode != 0
    assert "Could not fetch" in proc.stdout + proc.stderr


@pytest.mark.skipif(
    os.name != "nt",
    reason="the release validation runs under pwsh on Windows runners",
)
def test_previous_release_download_uses_authenticated_gh(tmp_path: Path) -> None:
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("PowerShell is not available")

    validate = _step_run(
        _read(WORKFLOW), "Validate candidate installer (upgrade, smoke, uninstall)"
    )
    # The download must go through gh (Go TLS) with the token, not curl.
    assert "gh release download" in validate
    assert "--repo $previousRepo" in validate
    assert "$previousRepo = 'hatermedia/clipper'" in validate
    assert "--pattern" in validate
    assert "--dir $env:RUNNER_TEMP" in validate
    assert "& curl.exe" not in validate
    # The hash pin is still checked before any execution.
    assert validate.index("gh release download") < validate.index("Get-FileHash $oldSetup")
    assert validate.index("Get-FileHash $oldSetup") < validate.index(
        "Invoke-SilentInstaller $oldSetup"
    )
    # No TLS verification is weakened anywhere in the workflow.
    workflow = _read(WORKFLOW)
    for relaxed in (
        "--insecure",
        "CURL_CA_BUNDLE",
        "SSL_CERT_FILE",
        "sslVerify=false",
        "http.sslVerify",
        "NODE_TLS_REJECT_UNAUTHORIZED",
    ):
        assert relaxed not in workflow
    # The download step receives the workflow token explicitly.
    assert "GH_TOKEN: ${{ github.token }}" in workflow


def test_previous_release_download_fails_closed_on_stubbed_gh(tmp_path: Path) -> None:
    """Exercise the pinned-download fragment with a stubbed gh, no real network.

    Only the small "download the predecessor" block is executed: the installer
    is replaced by a stub function, so nothing is installed or executed. This
    proves the exact CLI arguments, the fail-closed hash check and the ordering
    that keeps authentication before execution.
    """

    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("PowerShell is not available")

    validate = _step_run(
        _read(WORKFLOW), "Validate candidate installer (upgrade, smoke, uninstall)"
    )
    start = validate.index("if ($null -ne $previous) {")
    # The block ends just before the fresh-install else branch.
    end = validate.index("\nelse {", start)
    block = validate[start:end]
    assert "gh release download" in block
    assert "Get-FileHash $oldSetup" in block

    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    digest = "6bd1d8c9ab0f5e3ab9113c48f7bf19477d1d7bb8c5f0ad9d157a2720eb85fce1"
    body = f"stub previous installer bytes for {digest}".encode()
    pinned = hashlib.sha256(body).hexdigest()
    assert pinned != digest  # the stub must be pinned below to the fixture hash

    # The fragment under test, with the installer invocation replaced by a
    # marker (no execution). The pin lives in $previous.Sha256, so the fixture
    # table below supplies the fixture hash.
    fragment = block.replace(
        'Invoke-SilentInstaller $oldSetup "previous installer $oldVersion"',
        'Write-Host "WOULD-INSTALL $oldSetup"',
    )
    fragment = fragment.replace(
        'Assert-InstalledVersion $oldVersion "previous installer $oldVersion"', ""
    )
    script = tmp_path / "download.ps1"
    script.write_text(
        "function Invoke-SilentInstaller { param($Path, $Label) }\n"
        "$ErrorActionPreference = 'Stop'\n"
        "$version = '0.9.6'\n"
        "$predecessors = @{ '0.9.6' = @{ Tag = 'v0.9.4'; Version = '0.9.4'; "
        f"Sha256 = '{pinned}' }} }}\n"
        "$previous = $predecessors[$version]\n"
        + fragment
        + "\nif ((Test-Path variable:LASTEXITCODE)) { exit $LASTEXITCODE }\n",
        encoding="utf-8",
    )

    record = tmp_path / "args.txt"

    def run(
        exit_code: int, expected_body: bytes | None
    ) -> subprocess.CompletedProcess[str]:
        record.unlink(missing_ok=True)
        if os.name == "nt":
            # A .bat shim is only executable on Windows.
            (bin_dir / "gh.bat").write_text(
                "@echo off\n"
                'if defined STUB_RECORD echo %* > "%STUB_RECORD%"\n'
                f"exit /b {exit_code}\n",
                encoding="ascii",
            )
        else:
            # On POSIX the shim must be an executable script with a shebang,
            # otherwise PowerShell resolves the real gh instead.
            shim = bin_dir / "gh"
            shim.write_text(
                "#!/bin/sh\n"
                'if [ -n "$STUB_RECORD" ]; then '
                "printf '%s\\n' \"$*\" > \"$STUB_RECORD\"; fi\n"
                f"exit {exit_code}\n",
                encoding="ascii",
            )
            shim.chmod(0o755)
        if expected_body is not None:
            (runner_temp / "ClipperSetup-0.9.4.exe").write_bytes(expected_body)
        else:
            (runner_temp / "ClipperSetup-0.9.4.exe").unlink(missing_ok=True)
        env = dict(os.environ)
        env.update(
            {
                "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
                "RUNNER_TEMP": str(runner_temp),
                "GITHUB_REPOSITORY": "hatermedia/clipper",
                "GH_TOKEN": "stub-token",
                # Passed through the environment so paths containing spaces
                # survive the shim on both platforms.
                "STUB_RECORD": str(record),
            }
        )
        return subprocess.run(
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

    # gh is called with the pinned repository, tag and asset, and its failure
    # is terminal.
    proc = run(0, body)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "WOULD-INSTALL" in proc.stdout
    args = record.read_text(encoding="ascii")
    for expected in (
        "release download v0.9.4",
        "--repo hatermedia/clipper",
        "--pattern ClipperSetup-0.9.4.exe",
        "--dir",
    ):
        assert expected in args
    assert "--clobber" not in args

    # Tampered bytes must refuse before the installer would run.
    proc = run(0, b"tampered bytes")
    assert proc.returncode != 0
    assert "SHA-256 mismatch" in proc.stdout + proc.stderr
    assert "WOULD-INSTALL" not in proc.stdout

    # A missing download must not fall through to the hash check.
    proc = run(0, None)
    assert proc.returncode != 0
    assert "did not produce" in proc.stdout + proc.stderr
    assert "WOULD-INSTALL" not in proc.stdout

    # gh failing is terminal.
    proc = run(1, body)
    assert proc.returncode != 0
    assert "gh release download failed" in proc.stdout + proc.stderr
    assert "WOULD-INSTALL" not in proc.stdout


@pytest.mark.skipif(
    os.name != "nt",
    reason="the publish step runs under pwsh on Windows runners",
)
def test_publish_rechecks_the_remote_tag_for_manual_runs(tmp_path: Path) -> None:
    """A dispatch must not publish if the remote tag moved after checkout."""

    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("PowerShell is not available")

    publish = _step_run(_read(WORKFLOW), "Publish release")
    start = publish.index("if ($env:EVENT_NAME -eq 'workflow_dispatch') {")
    end = publish.index('$files = @(', start)
    check = publish[start:end]
    # The repository argument to a shell `git` call would be treated as a local
    # path, so the check must read the checkout's authenticated remote instead.
    assert "git ls-remote --tags origin" in check
    assert "$env:GITHUB_REPOSITORY" not in check

    commit = "3e531b2754aeede2b35900f9806727becae493e3"
    verify = tmp_path / "remote.ps1"
    verify.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "$tag = 'v0.9.6'\n"
        + check
        + "\nif ((Test-Path variable:LASTEXITCODE)) { exit $LASTEXITCODE }\n",
        encoding="utf-8",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    def run(
        remote: str, head: str, remote_code: str = "0"
    ) -> subprocess.CompletedProcess[str]:
        # A git.cmd shim: `ls-remote` prints the recorded remote refs (or fails
        # with the requested code), everything else prints the recorded HEAD.
        remote_file = tmp_path / "remote.txt"
        remote_file.write_text(remote, encoding="ascii")
        (bin_dir / "git.bat").write_text(
            "@echo off\n"
            'echo %* | findstr /C:"ls-remote" >nul\n'
            "if not errorlevel 1 (\n"
            f'  type "{remote_file}"\n'
            f"  exit /b {remote_code}\n"
            ")\n"
            f"echo {head}\n"
            "exit /b 0\n",
            encoding="ascii",
        )
        env = dict(os.environ)
        env.update(
            {
                "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
                "EVENT_NAME": "workflow_dispatch",
                "EXPECTED_COMMIT": commit,
            }
        )
        return subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(verify),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    annotated = f"{commit}\trefs/tags/v0.9.6^{{}}\n"
    proc = run(annotated, commit)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "still resolves" in proc.stdout

    # Annotated tag object line plus the peeled commit: the peeled line wins.
    mixed = "92a2a07e620c8d4b65d70718c2aa16807598903b\trefs/tags/v0.9.6\n" + annotated
    proc = run(mixed, commit)
    assert proc.returncode == 0, proc.stdout + proc.stderr

    # A moved remote tag must abort publication.
    proc = run(f"{'1' * 40}\trefs/tags/v0.9.6\n", commit)
    assert proc.returncode != 0
    assert "Refusing to publish" in proc.stdout + proc.stderr

    # ...and so must a reversed mismatch, or an unreadable remote.
    proc = run(annotated, "2" * 40)
    assert proc.returncode != 0
    assert "Refusing to publish" in proc.stdout + proc.stderr

    proc = run("", commit, remote_code="1")
    assert proc.returncode != 0
    assert "Could not read" in proc.stdout + proc.stderr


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
