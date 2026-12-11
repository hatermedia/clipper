"""Static contracts for the future manual release automation.

These tests inspect the workflow/script source. They never build, sign, install,
publish, contact GitHub, or read a real key. The packaged QA harness is
deliberately absent: the pipeline must fail closed until it is implemented and
reviewed.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE_DIR = ROOT / ".github" / "release"
FUTURE = WORKFLOWS / "release-future.yml"
PUBLISH = WORKFLOWS / "release-publish.yml"
EXISTING = WORKFLOWS / "release.yml"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _job_block(workflow: str, name: str) -> str:
    marker = f"\n  {name}:\n"
    start = workflow.index(marker) + len(marker)
    match = re.search(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", workflow[start:])
    end = start + match.start() if match else len(workflow)
    return workflow[start:end]


def _step_run(workflow: str, step_name: str) -> str:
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


def test_future_build_is_manual_only_and_read_only() -> None:
    workflow = _read(FUTURE)
    assert "on:\n  workflow_dispatch:" in workflow
    assert "\npush:" not in workflow
    assert "\ntags:" not in workflow
    assert "schedule:" not in workflow
    assert "permissions:\n  contents: read\n  actions: read" in workflow
    assert "contents: write" not in workflow


def test_plan_pins_exact_main_commit_version_and_mode() -> None:
    workflow = _read(FUTURE)
    for name in (
        "source_commit",
        "version",
        "mode",
        "release_tag",
        "base_version",
        "base_release_tag",
        "base_manifest_sha256",
        "base_checksums_sha256",
        "base_signature_sha256",
        "base_portable_sha256",
    ):
        assert f"      {name}:" in workflow, name

    plan = _job_block(workflow, "plan")
    assert "github.ref == 'refs/heads/main'" in plan
    assert "github.event_name == 'workflow_dispatch'" in plan
    assert "persist-credentials: false" in plan
    assert "ref: ${{ github.event.inputs.source_commit }}" in plan

    resolve = _read(RELEASE_DIR / "resolve-release-plan.ps1")
    common = _read(RELEASE_DIR / "release-common.ps1")
    assert "merge-base --is-ancestor" in common
    assert "GITHUB_SHA" in common
    assert "refs/heads/main" in common
    assert "^[0-9a-f]{40}$" in _read(RELEASE_DIR / "release-common.ps1")
    assert "^[0-9]+\\.[0-9]+\\.[0-9]+$" in resolve
    assert "UPDATE_PUBLIC_KEYS" in _read(RELEASE_DIR / "release-common.ps1")
    assert "COMPACT_UPDATES = True" in _read(RELEASE_DIR / "release-common.ps1")
    assert "RELEASE_NOTES_v" in _read(RELEASE_DIR / "release-common.ps1")


def test_build_is_launcher_aware_unsigned_and_tool_pinned() -> None:
    workflow = _read(FUTURE)
    launcher = _step_run(workflow, "Build stable launcher")
    assert "build_launcher.ps1" in launcher
    assert "LAUNCHER_BUNDLE_DIR" in launcher
    assert "LAUNCHER_METADATA" in launcher

    installer = _step_run(workflow, "Build unsigned installer with same-build manifest")
    for flag in (
        "build_installer.ps1",
        "-EmitCompactManifest",
        "-StableLauncherSource",
        "-EnableRecovery",
        "-SetupInterlock",
    ):
        assert flag in installer, flag
    assert "-SigningKey" not in installer
    assert "must be unsigned" in installer
    assert "full-only mode produced" in installer

    venv = _step_run(workflow, "Create build venv")
    assert 'pyinstaller==6.22.3' in venv
    assert 'PySide6==6.12.0' in venv

    nsis = _step_run(workflow, "Install NSIS 3.11")
    assert "c7d27f780ddb6cffb4730138cd1591e841f4b7edb155856901cdf5f214394fa1" in nsis
    assert nsis.index("Get-FileHash") < nsis.index("Expand-Archive")

    ffmpeg = _step_run(workflow, "Stage pinned FFmpeg binaries")
    assert "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd" in ffmpeg
    assert ffmpeg.index("Get-FileHash") < ffmpeg.index("Expand-Archive")

    tests = _step_run(workflow, "Run approved source suite")
    assert "pytest" in tests
    test_step = workflow[
        workflow.index("- name: Run approved source suite") :
        workflow.index("- name: Build stable launcher")
    ]
    assert "CLIPPER_E2E" in test_step


def test_compact_mode_authenticates_pinned_base_assets_and_fails_nonreleasable() -> None:
    workflow = _read(FUTURE)
    download = _step_run(workflow, "Download pinned compact base assets")
    assert "gh release download" in download
    assert "--pattern" in download
    for pin in (
        "manifest_sha256",
        "checksums_sha256",
        "signature_sha256",
        "portable_sha256",
    ):
        assert f"$base.{pin}" in download, pin
    assert "Get-FileHash" in download
    assert download.index("Get-FileHash") < download.index("Expand-Archive")
    assert "does not list the pinned" in download

    stage = _step_run(workflow, "Stage compact metadata from the pinned base release")
    assert "prepare_compact_release.py" in stage
    assert "--base-signature" in stage
    assert "--base-public-key" in stage
    assert "--allow-unsigned" in stage
    assert "--allow-unsigned-base" not in stage
    assert "base_authenticated" in stage
    assert "target_authenticated" in stage
    assert "releasable" in stage
    assert "setup_interlock_protocol" in stage
    assert "verify-staged" in stage


def test_signing_is_a_separate_gated_job_and_fails_closed() -> None:
    workflow = _read(FUTURE)
    gate = _job_block(workflow, "signing-gate")
    assert "CLIPPER_SIGNING_ENVIRONMENT_READY" in gate
    assert "exit 1" in gate
    assert "configure a protected environment" in gate.lower()
    assert "needs: [plan, signing-gate]" in _job_block(workflow, "build")

    sign = _job_block(workflow, "sign")
    assert "needs: [plan, build]" in sign
    assert "environment:" in sign
    assert "clipper-release-signing" in sign
    assert "vars.CLIPPER_SIGNING_ENVIRONMENT_READY == 'true'" in sign
    assert "CLIPPER_SIGNING_KEY: ${{ secrets.CLIPPER_SIGNING_KEY }}" in sign
    assert "contents: write" not in sign

    for other in ("build", "signed-qa"):
        block = _job_block(workflow, other)
        assert "secrets." not in block, other
        assert "CLIPPER_SIGNING_KEY" not in block, other
    assert "environment:" not in _job_block(workflow, "signed-qa")

    script = _read(RELEASE_DIR / "sign-checksums.ps1")
    assert "CLIPPER_SIGNING_KEY" in script
    assert "Refusing to sign" in script
    assert "signing.public_key" in script
    assert "-ceq $ExpectedPublicKey" in script
    assert "sign_release.py') sign" in script
    assert "sign_release.py') verify" in script
    assert "Remove-Item -LiteralPath $tempKey" in script
    assert "Get-Sha256 $versionedSums" in script
    assert "$text.Contains($seed)" in script
    assert "Write-Host $seed" not in script
    assert "Write-Output $seed" not in script


def test_signed_qa_is_unprivileged_and_packaged_qa_fails_closed() -> None:
    workflow = _read(FUTURE)
    qa = _job_block(workflow, "signed-qa")
    assert "contents: read" in qa
    assert "contents: write" not in qa
    assert "secrets." not in qa

    verify = _step_run(workflow, "Verify signed release artifacts")
    verifier = _read(RELEASE_DIR / "verify-signed-release.ps1")
    assert "verify_release.py" in verifier
    assert "publish-check" in verifier
    assert "verify-staged" in verifier
    assert "Test-InterlockMarker" in verifier
    assert "verify-signed-release.ps1" in verify
    assert "Signed-artifact QA failed" in verify

    static_upload = qa.index("- name: Upload signed static QA report")
    packaged = qa.index("- name: Run packaged QA harness (fail closed if absent)")
    assert static_upload < packaged
    hook = _step_run(workflow, "Run packaged QA harness (fail closed if absent)")
    assert "qa-packaged\\run.ps1" in hook
    assert "No packaged QA harness is committed" in hook
    assert "qa-packaged-report.json" in hook
    assert "Packaged QA did not pass" in hook

    assert not (RELEASE_DIR / "qa-packaged" / "run.ps1").exists(), (
        "The packaged QA harness is not implemented; keeping it absent is what "
        "makes the pipeline fail closed."
    )
    contract = _read(RELEASE_DIR / "qa-packaged" / "CONTRACT.md")
    assert "clipper-packaged-qa" in contract
    assert "installer_sha256" in contract
    assert "payload_parity" in contract


def test_publication_is_separate_manual_protected_and_never_clobbers() -> None:
    workflow = _read(PUBLISH)
    assert "on:\n  workflow_dispatch:" in workflow
    assert "\npush:" not in workflow
    assert "\ntags:" not in workflow
    assert "schedule:" not in workflow

    gate = _job_block(workflow, "publication-gate")
    assert "CLIPPER_PUBLICATION_ENVIRONMENT_READY" in gate
    assert "exit 1" in gate
    assert "configure a protected publication environment" in gate.lower()

    publish = _job_block(workflow, "publish")
    assert "needs: publication-gate" in publish
    assert "environment:" in publish
    assert "clipper-release-publication" in publish
    assert "vars.CLIPPER_PUBLICATION_ENVIRONMENT_READY == 'true'" in publish
    assert "contents: write" in publish
    assert "actions: read" in publish

    run_check = _step_run(workflow, "Verify referenced release run succeeded")
    assert "gh run view" in run_check
    assert "conclusion" in run_check
    assert "workflow_dispatch" in run_check
    assert "release-future" in run_check
    assert "headBranch" in run_check

    script = _read(RELEASE_DIR / "publish-release.ps1")
    assert "qa-static-report.json" in script
    assert "qa-packaged-report.json" in script
    assert "payload_parity" in script
    assert "installer_sha256" in script
    assert "portable_sha256" in script
    assert "gh api" in script
    assert "--draft" in script
    assert "--verify-tag" in script
    assert "--draft=false" in script
    assert "--latest" in script
    assert "gh release download" in script
    assert "Draft asset digest mismatch" in script
    assert "checksumAssets" in script
    assert '$allDigests.ContainsKey($file.Name)' in script
    assert 'SHA256SUMS-$Version.txt.sig' in script
    for forbidden in ("--clobber", "git tag", "release delete"):
        assert forbidden not in script, forbidden
    common = _read(RELEASE_DIR / "release-common.ps1")
    # The checksum files are emitted next to, not inside, the signed list.
    assert "$names.Add('SHA256SUMS.txt')" not in common


def test_existing_release_and_manual_paths_are_preserved() -> None:
    existing = _read(EXISTING)
    assert "tags: ['v*']" in existing
    assert "workflow_dispatch:" in existing
    assert "refs/heads/main" in existing
    assert "--verify-tag" in existing
    assert "release-future" not in existing
    assert "release-publish" not in existing

    docs = _read(ROOT / "docs" / "RELEASE_AUTOMATION.md")
    assert "not release-ready" in docs
    assert "release.yml" in docs
    assert "E2E_0.9.10.md" in docs
    assert "CLIPPER_SIGNING_ENVIRONMENT_READY" in docs
    assert "CLIPPER_PUBLICATION_ENVIRONMENT_READY" in docs
    assert "auto-creat" in docs
    assert "Packaged QA harness" in docs


def test_workflow_inputs_are_env_only_inside_scripts() -> None:
    for workflow in (FUTURE, PUBLISH):
        text = _read(workflow)
        for step in re.findall(r"- name: [^\n]+\n(?:.*?\n)*?          run: \|\n((?:            .*\n)+)", text):
            assert "${{" not in step, workflow.name
            assert "github.event.inputs" not in step, workflow.name

    future = _read(FUTURE)
    assert "INPUT_SOURCE_COMMIT: ${{ github.event.inputs.source_commit }}" in future
    assert "INPUT_MODE: ${{ github.event.inputs.mode }}" in future


def test_unprovisioned_environment_cannot_be_used_without_admin_gate() -> None:
    future = _read(FUTURE)
    assert "CLIPPER_SIGNING_ENVIRONMENT_READY" in _job_block(future, "sign")
    publish = _read(PUBLISH)
    assert "CLIPPER_PUBLICATION_ENVIRONMENT_READY" in _job_block(publish, "publish")
    # The workflow must not claim that an environment name is itself protection.
    assert "Environment names are not a protection boundary" in future
    assert "An environment name is not a protection boundary" in publish
