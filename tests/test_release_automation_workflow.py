"""Static and synthetic contracts for the no-key future manual release automation.

These tests inspect the workflow/script source and run one isolated synthetic
PowerShell identity check. They never build, sign, install, publish, contact
GitHub, or read a real key. Both the full-only and compact packaged QA harnesses
are committed; publication fails closed unless the exact signing response
provenance, API identity, digests and every required check are proven.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE_DIR = ROOT / ".github" / "release"
FUTURE = WORKFLOWS / "release-future.yml"
PUBLISH = WORKFLOWS / "release-publish.yml"
EXISTING = WORKFLOWS / "release.yml"
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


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


def _ordered_map_keys(script: str, marker: str, start: int = 0) -> list[str]:
    """Extract the keys of one PowerShell `[ordered]@{ ... }` literal.

    Reads the actual source so a writer/reader shape drift is detected without
    duplicating the expected key list in the test.
    """
    body_start = script.index(marker, start) + len(marker)
    keys: list[str] = []
    for line in script[body_start:].splitlines():
        if line.strip() == "}":
            return keys
        match = re.match(r"\s+([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if match:
            keys.append(match.group(1))
    raise AssertionError(f"unterminated PowerShell map after {marker!r}")


def _top_level_ordered_map_keys(script: str, marker: str, start: int = 0) -> list[str]:
    """Extract only top-level keys from one nested PowerShell `[ordered]@{ ... }`.

    Nested maps and inline `if (...) { ... }` expressions are skipped by
    tracking brace depth, so the result is the exact provenance schema rather
    than every key mentioned in the block.
    """
    body_start = script.index(marker, start) + len(marker)
    depth = 1
    keys: list[str] = []
    for line in script[body_start:].splitlines():
        if depth == 1:
            match = re.match(r"\s+([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
            if match:
                keys.append(match.group(1))
        depth += line.count("{") - line.count("}")
        if depth <= 0:
            return keys
    raise AssertionError(f"unterminated PowerShell map after {marker!r}")


def _quoted_list(script: str, marker: str, start: int = 0) -> list[str]:
    """Extract the quoted entries of one PowerShell `@( ... )` literal."""
    body_start = script.index(marker, start) + len(marker)
    body: list[str] = []
    for line in script[body_start:].splitlines():
        if line.strip().startswith(")"):
            break
        body.append(line)
    if not body:
        raise AssertionError(f"no entries after {marker!r}")
    return re.findall(r"'([^']+)'", "\n".join(body))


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
    assert "ref: ${{ github.sha }}" in plan
    assert "ref: ${{ github.event.inputs.source_commit }}" not in plan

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


def test_trusted_source_gate_precedes_every_privileged_job() -> None:
    workflow = _read(FUTURE)
    trusted = _job_block(workflow, "trusted-source")
    assert "EVENT_REF: ${{ github.ref }}" in trusted
    assert "DISPATCH_SHA: ${{ github.sha }}" in trusted
    assert "REQUESTED_COMMIT: ${{ github.event.inputs.source_commit }}" in trusted
    assert '"$EVENT_REF" != "refs/heads/main"' in trusted
    assert '"$EVENT_NAME" != "workflow_dispatch"' in trusted
    assert "^[0-9a-f]{40}$" in trusted
    assert '"$REQUESTED_COMMIT" != "$DISPATCH_SHA"' in trusted
    assert "must equal the dispatch commit" in trusted

    assert "needs: trusted-source" in _job_block(workflow, "sign-request-gate")
    assert "needs: [trusted-source, sign-request-gate]" in _job_block(workflow, "plan")
    assert "needs: [plan, sign-request-gate]" in _job_block(workflow, "build")
    assert "needs: [plan, build]" in _job_block(workflow, "sign-request")

    # Every trusted checkout uses the immutable dispatch SHA, never an input or
    # artifact-provided ref, and no checkout may persist credentials.
    checkouts = re.findall(
        r"- name: [^\n]*\n\s+uses: [^\n]+\n\s+with:\n\s+ref: ([^\n]+)\n",
        workflow,
    )
    assert len(checkouts) == 3, checkouts
    for ref in checkouts:
        assert ref.strip() == "${{ github.sha }}", ref
    assert "persist-credentials: false" in workflow
    assert "needs.plan.outputs.source_commit }}" in workflow  # env data only, not a checkout ref

    # A release commit cannot substitute the scripts that run with the signing
    # request: the plan and build each bind the trusted dispatch SHA, and the
    # request script re-binds it itself (asserted in the request contract test).
    for step in ("Resolve and validate release plan", "Assert hosted builder, exact plan and clean source"):
        body = _step_run(workflow, step)
        assert "GITHUB_SHA" in body, step

    # Third-party actions are immutable full-SHA pins, not floating majors.
    uses = re.findall(r"(?m)^\s+uses: ([^\n]+)$", workflow)
    assert uses, "no action pins found"
    for entry in uses:
        assert re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}( # v[0-9.]+)?", entry), entry
    assert "actions/checkout@v4" not in workflow
    assert "actions/setup-python@v5" not in workflow
    assert "actions/upload-artifact@v4" not in workflow
    assert "actions/download-artifact@v4" not in workflow

    assert "secrets." not in _job_block(workflow, "trusted-source")
    docs = _read(ROOT / "docs" / "RELEASE_AUTOMATION.md")
    assert "environment secret" in docs
    assert "Do not store the signing key as a repository" in docs
    assert "deployment-branch restriction" in docs
    assert "attestations" in docs
    assert "source_commit == github.sha" in docs
    assert "approved outbound local signer" in docs
    assert "no broker permissions" in docs
    assert "no secret fallback" in docs
    assert "unprovisioned" in docs


def test_signing_request_is_separate_gated_no_key_job_and_fails_closed() -> None:
    workflow = _read(FUTURE)
    gate = _job_block(workflow, "sign-request-gate")
    assert "CLIPPER_RELEASE_MAINTAINER" in gate
    assert "DISPATCH_NONCE" in gate
    assert "ACTOR" in gate
    assert "TRIGGERING_ACTOR" in gate
    assert "clipper-release-sign-request" not in gate
    assert "RUN_ATTEMPT" in gate
    assert "exit 1" in gate
    assert "approved maintainer" in gate
    assert "needs: [plan, sign-request-gate]" in _job_block(workflow, "build")

    request = _job_block(workflow, "sign-request")
    assert "needs: [plan, build]" in request
    assert "environment:" in request
    assert "clipper-release-sign-request" in request
    assert "vars.CLIPPER_RELEASE_MAINTAINER != ''" in request
    assert "github.run_attempt == 1" in request
    assert "secrets." not in request
    assert "CLIPPER_SIGNING_KEY" not in request
    assert "sign-checksums.ps1" not in request
    assert "contents: write" not in request

    # The old env-secret signing and trailing signed-QA jobs are gone from this
    # request-only workflow. The legacy env-secret sign-checksums.ps1 remains for
    # historical paths, but nothing here invokes it. The approved outbound local
    # signer is separate, runs off GitHub, and is not a hosted or CLI signer.
    assert "\n  sign:\n" not in workflow
    assert "\n  signed-qa:\n" not in workflow

    for other in ("build", "sign-request"):
        block = _job_block(workflow, other)
        assert "secrets." not in block, other
        assert "CLIPPER_SIGNING_KEY" not in block, other
    assert "environment:" not in _job_block(workflow, "build")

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


def test_pure_contract_shape_tests_run_unprivileged_not_in_signer() -> None:
    workflow = _read(FUTURE)
    plan = _job_block(workflow, "plan")
    step = _step_run(workflow, "Run pure compact QA contract shape tests")
    assert "qa_tools" in step
    assert "Test-CompactContract.ps1" in step
    assert "test_contract_shapes.py" in step
    assert "unittest" in step
    # Pure shape checks: no installer, app, product import, dependency install or key.
    for forbidden in ("build_installer", "build_desktop", "ClipperSetup", "pip install", "SigningKey"):
        assert forbidden not in step, forbidden
    # Unprivileged preflight: read-only, no secrets, before plan/build/request work.
    assert "contents: read" in plan
    assert "secrets." not in plan
    assert plan.index("Run pure compact QA contract shape tests") < plan.index(
        "Resolve and validate release plan"
    )
    # The protected request job must never run harness shape tests.
    request = _job_block(workflow, "sign-request")
    assert "Test-CompactContract.ps1" not in request
    assert "test_contract_shapes.py" not in request
    assert "qa_tools" not in request
    # The Python contract suite stays stdlib-only and synthetic.
    shapes = _read(RELEASE_DIR / "qa-packaged" / "qa_tools" / "test_contract_shapes.py")
    assert "tempfile" in shapes
    for forbidden in ("import clipper", "requests", "urllib"):
        assert forbidden not in shapes, forbidden


def test_compact_harness_reproduces_pwsh_module_path_before_product_processes() -> None:
    qa = RELEASE_DIR / "qa-packaged"
    preflight_path = qa / "qa_tools" / "ps51_preflight.py"
    assert preflight_path.is_file(), "The QA-only PowerShell preflight must be committed."
    preflight = _read(preflight_path)
    for fragment in (
        "WindowsPowerShell",
        "assert_system_host",
        "Get-FileHash",
        "PSModulePath",
        "pwsh_module_path_detected",
        "inherited_psmodulepath",
        "corrected",
        "hash_identity",
    ):
        assert fragment in preflight, fragment
    # It must remain QA-only: no wrapper/shim install and no TLS bypass.
    for forbidden in ("CERT_NONE", "verify=False", "--insecure",
                      "NODE_TLS_REJECT_UNAUTHORIZED"):
        assert forbidden not in preflight, forbidden

    compact = _read(qa / "compact.ps1")
    assert "Initialize-CompactPowerShellEnvironment" in compact
    assert "Assert-CompactStagedEnvelopeEnvironment" in compact
    assert "ps51_preflight.py" in compact
    assert "$env:PSModulePath = [string]$script:CompactCleanPSModulePath" in compact
    assert "$env:PSModulePath = $savedModulePath" in compact
    assert "powershell-preflight.json" in compact
    assert "staged-powershell-preflight.json" in compact
    assert "staged-envelope-evidence.json" in compact
    assert "ClipperPayload-$script:CompactVersion.json" in compact
    for forbidden in ("CERT_NONE", "verify=False", "--insecure",
                      "NODE_TLS_REJECT_UNAUTHORIZED"):
        assert forbidden not in compact, forbidden
    # The verified environment is established before any packaged process starts.
    runtime = compact[compact.index("function Invoke-CompactRuntimeProof") :]
    assert runtime.index("Initialize-CompactPowerShellEnvironment") < runtime.index(
        "Invoke-SilentInstaller"
    )

    harness = _read(qa / "run.ps1")
    assert "CompactCleanPSModulePath" in harness
    assert harness.index("$savedModulePath = $env:PSModulePath") < harness.index(
        "$proc = Start-Process -FilePath $Path"
    )

    contract = _read(qa / "CONTRACT.md")
    assert "Windows PowerShell 5.1 preflight" in contract
    assert "staged-envelope-evidence.json" in contract
    assert "no product file, wrapper" in contract.lower()


def test_packaged_qa_machinery_is_preserved_for_response_wave() -> None:
    workflow = _read(FUTURE)
    # The signed-QA job is intentionally absent from this request-only workflow.
    # Its exact source at commit 79340c6 is preserved for the dedicated response
    # workflow; the harness scripts themselves remain committed and unmodified.
    assert "\n  signed-qa:\n" not in workflow
    assert "qa-packaged" not in _job_block(workflow, "sign-request")

    verifier = _read(RELEASE_DIR / "verify-signed-release.ps1")
    assert "verify_release.py" in verifier
    assert "publish-check" in verifier
    assert "verify-staged" in verifier
    assert "Test-InterlockMarker" in verifier

    harness_path = RELEASE_DIR / "qa-packaged" / "run.ps1"
    assert harness_path.is_file(), "The packaged QA harness must be committed."
    harness = _read(harness_path)
    assert "[Parameter(Mandatory = $true)][string]$SignedRoot" in harness
    assert "[Parameter(Mandatory = $true)][string]$Mode" in harness
    assert "[string]$BaseAssetsRoot = ''" in harness
    assert "[string]$StaticQaReport = ''" in harness
    assert "Assert-ReleaseContext -ForbidSigningKey" in harness
    for credential in ("GH_TOKEN", "GITHUB_TOKEN", "CLIPPER_SIGNING_KEY"):
        assert credential in harness, credential
    assert "The hosted runner is not clean" in harness
    assert "packaging\\verify_release.py" in harness
    assert "packaging\\check_payload_parity.py" in harness
    assert "--smoke-test" in harness
    assert "Uninstall.exe" in harness
    assert "sentinels_preserved" in harness
    assert "launcher.json" in harness
    assert "ClipperLauncher.build.json" in harness
    assert "compact_runtime" in harness
    assert "compact.ps1" in harness
    for binding in ("plan_sha256", "build_report_sha256", "signing_report_sha256",
                    "base_manifest_sha256", "base_installer_sha256", "base_checksums_sha256",
                    "base_signature_sha256", "base_portable_sha256"):
        assert binding in harness, binding

    compact = _read(RELEASE_DIR / "qa-packaged" / "compact.ps1")
    for check in ("compact_apply_relaunch", "automatic_full_fallback",
                  "fallback_once", "fallback_no_manual_restart"):
        assert check in compact, check
    assert "compact_runtime" in compact

    # The harness may not download, build, sign or publish.
    for forbidden in ("gh release", "Invoke-WebRequest", "Invoke-RestMethod", "curl.exe",
                      "build_installer.ps1", "sign_release.py", "git push"):
        assert forbidden not in harness, forbidden

    helper = RELEASE_DIR / "qa-packaged" / "verify_base_assets.py"
    assert helper.is_file(), "Compact base authentication helper is missing."
    helper_text = _read(helper)
    assert "authenticate_base" in helper_text
    assert "allow_unsigned_base=False" in helper_text
    assert "compact runtime proof is reported separately" in helper_text
    assert "installer_sha256" in helper_text

    contract = _read(RELEASE_DIR / "qa-packaged" / "CONTRACT.md")
    assert "clipper-packaged-qa" in contract
    assert "installer_sha256" in contract
    assert "base_installer_sha256" in contract
    assert "payload_parity" in contract
    assert "full-only and compact runtime proofs implemented" in contract
    assert "no manual app restart" in contract
    assert "compact_apply_relaunch" in contract
    assert "automatic_full_fallback" in contract


def test_publication_is_separate_manual_protected_and_never_clobbers() -> None:
    workflow = _read(PUBLISH)
    assert "on:\n  workflow_dispatch:" in workflow
    assert "\npush:" not in workflow
    assert "\ntags:" not in workflow
    assert "schedule:" not in workflow
    for name in ("response_run_id", "build_run_id", "request_sha256"):
        assert f"      {name}:" in workflow, name

    gate = _job_block(workflow, "publication-gate")
    assert "CLIPPER_PUBLICATION_ENVIRONMENT_READY" in gate
    assert "EXPECTED_MAINTAINER" in gate
    assert "GITHUB_ACTOR" in gate
    assert "GITHUB_TRIGGERING_ACTOR" in gate
    assert "trusted maintainer" in gate
    assert "exit 1" in gate
    assert "configure a protected publication environment" in gate.lower()
    assert "main-only deployment branch policy" in gate
    assert "no required reviewers" in gate
    assert "response_run_id must be a positive numeric run id" in gate
    assert "build_run_id must be a positive numeric run id" in gate
    assert "request_sha256 must be 64 lowercase hex" in gate

    publish = _job_block(workflow, "publish")
    assert "needs: publication-gate" in publish
    assert "environment:" in publish
    assert "clipper-release-publication" in publish
    assert "vars.CLIPPER_PUBLICATION_ENVIRONMENT_READY == 'true'" in publish
    assert "contents: write" in publish
    assert "actions: read" in publish
    assert "secrets." not in publish
    assert "CLIPPER_SIGNING_KEY" not in publish

    run_check = _step_run(
        workflow, "Verify published signing response run and artifact API identity"
    )
    for fragment in (
        "gh api",
        "actions/runs/$env:INPUT_RESPONSE_RUN_ID",
        "actions/runs/$env:INPUT_BUILD_RUN_ID",
        "release-sign-response",
        ".github/workflows/release-sign-response.yml",
        "release-future",
        ".github/workflows/release-future.yml",
        "actions/workflows/release-sign-response.yml",
        "actions/workflows/release-future.yml",
        "response-workflow.json",
        "build-workflow.json",
        "Assert-RunWorkflowIdentity",
        "Test-ExactRunPath",
        "workflow_id",
        "[string]$Run.workflow_id -cne [string]$Workflow.id",
        "[string]$Workflow.name -cne $ExpectedName",
        "repository.full_name",
        "workflow_dispatch",
        "status",
        "conclusion",
        "head_sha",
        "head_branch",
        "run_attempt",
        "previous_attempt_url",
        "actor.login",
        "triggering_actor.login",
        "display_title",
        "Clipper release response $env:INPUT_BUILD_RUN_ID $env:INPUT_REQUEST_SHA256",
        "Clipper release request [0-9a-f]{32}",
        "actions/runs/$env:INPUT_RESPONSE_RUN_ID/jobs?per_page=100",
        "actions/runs/$env:INPUT_RESPONSE_RUN_ID/artifacts?per_page=100",
        "workflow_run.id",
        "workflow_run.head_sha",
    ):
        assert fragment in run_check, fragment

    download = _step_run(
        workflow, "Download the exact signing response and request artifacts"
    )
    assert "gh run download" in download
    for name in (
        "RESPONSE_PROVENANCE_ARTIFACT",
        "RESPONSE_SIGNED_ARTIFACT",
        "RESPONSE_STATIC_QA_ARTIFACT",
        "RESPONSE_PACKAGED_QA_ARTIFACT",
        "RESPONSE_PLAN_ARTIFACT",
        "BUILD_REQUEST_ARTIFACT",
    ):
        assert f"$env:{name}" in download, name
    for name in (
        "clipper-sign-response-${{ github.event.inputs.build_run_id }}-1",
        "clipper-sign-request-${{ github.event.inputs.build_run_id }}-1",
        "clipper-${{ github.event.inputs.version }}-${{ github.event.inputs.mode }}-signed",
        "clipper-${{ github.event.inputs.version }}-${{ github.event.inputs.mode }}-qa",
        "clipper-${{ github.event.inputs.version }}-${{ github.event.inputs.mode }}-qa-packaged",
        "clipper-release-plan",
    ):
        assert name in workflow, name

    script = _read(RELEASE_DIR / "publish-release.ps1")
    assert "qa-static-report.json" in script
    assert "qa-packaged-report.json" in script
    assert "response-provenance.json" in script
    assert "EXPECTED_MAINTAINER" in script
    assert "The publication dispatch actor is not the trusted maintainer." in script
    assert "The publication triggering actor is not the trusted maintainer." in script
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


def test_publication_accepts_real_canonical_run_paths_and_exact_main_suffix() -> None:
    """GitHub's run API emits canonical bare paths, not a forced main suffix.

    The publisher and the inline fail-fast check must accept the real canonical
    path and only the exact `@refs/heads/main` alternate. Any other branch, tag
    or suffix stays refused, while event/branch/SHA/actor/repository pins remain.
    """
    workflow = _read(PUBLISH)
    script = _read(RELEASE_DIR / "publish-release.ps1")
    run_check = _step_run(
        workflow, "Verify published signing response run and artifact API identity"
    )

    # Real canonical response/build run paths and the authoritative workflow
    # registry identity (id/name/path) are pinned in both places.
    assert ".github/workflows/release-sign-response.yml" in run_check
    assert ".github/workflows/release-future.yml" in run_check
    assert "function Test-ExactRunPath" in run_check
    assert "function Assert-RunWorkflowIdentity" in run_check
    assert (
        'return ($Value -ceq $WorkflowPath -or '
        '$Value -ceq "$WorkflowPath@refs/heads/main")'
    ) in run_check
    for line in (
        "Assert-RunWorkflowIdentity $run $responseWorkflow "
        "'.github/workflows/release-sign-response.yml' 'release-sign-response' "
        "'The response run'",
        "Assert-RunWorkflowIdentity $build $buildWorkflow "
        "'.github/workflows/release-future.yml' 'release-future' "
        "'The original build run'",
    ):
        assert line in run_check, line
    assert "[string]$Run.workflow_id -cne [string]$Workflow.id" in run_check
    assert "repository.full_name" in run_check

    assert "function Test-ExactRunPath" in script
    assert "function Assert-RunWorkflowIdentity" in script
    assert (
        'return ($Value -ceq $WorkflowPath -or '
        '$Value -ceq "$WorkflowPath@refs/heads/main")'
    ) in script
    for line in (
        "Assert-RunWorkflowIdentity -Run $responseRun -Workflow $responseWorkflow "
        "-WorkflowPath '.github/workflows/release-sign-response.yml' "
        "-ExpectedName 'release-sign-response' -Label 'Published response'",
        "Assert-RunWorkflowIdentity -Run $buildRun -Workflow $buildWorkflow "
        "-WorkflowPath '.github/workflows/release-future.yml' "
        "-ExpectedName 'release-future' -Label 'Original build'",
    ):
        assert line in script, line
    assert "[string]$Run.workflow_id -ceq [string]$Workflow.id" in script
    assert "repository.full_name" in script

    # The live API reports the custom run title in `run.name`; never compare it
    # to the registry workflow name (the deterministic live failure).
    for text in (run_check, script):
        assert "$run.name -cne 'release-sign-response'" not in text
        assert "$build.name -cne 'release-future'" not in text

    # No forced suffix-only check or wildcard ref may remain in either place.
    assert "release-sign-response.yml@refs/heads/main'" not in run_check
    assert "release-future.yml@refs/heads/main'" not in run_check
    assert "responseRun.path -ceq '.github/workflows/release-sign-response.yml@refs/heads/main'" not in script
    assert "buildRun.path -ceq '.github/workflows/release-future.yml@refs/heads/main'" not in script
    for forbidden in ("refs/heads/dev", "refs/tags/", "release-sign-response.yml*"):
        assert forbidden not in run_check
        assert forbidden not in script


def test_publisher_run_identity_helper_accepts_live_shape_and_rejects_wrong_registry(
    tmp_path: Path,
) -> None:
    """Synthetic regression for run 48889983778's custom REST `name` shape.

    The live run reports its custom title in `run.name`; identity comes from the
    workflow registry id/name/path. A wrong workflow id or path must still fail
    even though the custom display title is correct.
    """
    if os.name != "nt" or not POWERSHELL:
        pytest.skip("the publisher identity helper runs on the Windows release runner")
    script = _read(RELEASE_DIR / "publish-release.ps1")
    start = script.index("function Test-ExactRunPath {")
    end = script.index("\n}\n", script.index("function Assert-RunWorkflowIdentity {")) + len("\n}\n")
    helpers = script[start:end]
    harness = f"""
$ErrorActionPreference = 'Stop'
function Assert-True([bool]$Condition, [string]$Message) {{
    if (-not $Condition) {{ throw $Message }}
}}
{helpers}
$path = '.github/workflows/release-future.yml'
$cases = @(
    [pscustomobject]@{{ name='live_shape'; ok=$true; run_id=777; run_path=$path; wf_id=777; wf_name='release-future'; wf_path=$path }},
    [pscustomobject]@{{ name='exact_main_suffix'; ok=$true; run_id=777; run_path="$path@refs/heads/main"; wf_id=777; wf_name='release-future'; wf_path=$path }},
    [pscustomobject]@{{ name='wrong_run_workflow_id'; ok=$false; run_id=778; run_path=$path; wf_id=777; wf_name='release-future'; wf_path=$path }},
    [pscustomobject]@{{ name='wrong_registry_path'; ok=$false; run_id=777; run_path=$path; wf_id=777; wf_name='release-future'; wf_path='.github/workflows/release.yml' }},
    [pscustomobject]@{{ name='wrong_registry_name'; ok=$false; run_id=777; run_path=$path; wf_id=777; wf_name='release'; wf_path=$path }},
    [pscustomobject]@{{ name='wrong_run_path'; ok=$false; run_id=777; run_path='.github/workflows/release.yml@refs/heads/main'; wf_id=777; wf_name='release-future'; wf_path=$path }}
)
foreach ($case in $cases) {{
    $run = [pscustomobject]@{{
        workflow_id = $case.run_id
        path = $case.run_path
        display_title = 'Clipper release request 297e0bc4231b73a4b3a7403f9f169f13'
    }}
    $workflow = [pscustomobject]@{{
        id = $case.wf_id
        name = $case.wf_name
        path = $case.wf_path
    }}
    $threw = $false
    try {{
        Assert-RunWorkflowIdentity -Run $run -Workflow $workflow -WorkflowPath $path -ExpectedName 'release-future' -Label 'Original build'
    }}
    catch {{
        $threw = $true
    }}
    if ($threw -eq [bool]$case.ok) {{
        throw "identity case '$($case.name)' accepted=$(-not $threw) but expected $($case.ok)."
    }}
}}
Write-Host 'publisher identity helper synthetic cases ok'
"""
    harness_path = tmp_path / "publisher-identity.ps1"
    harness_path.write_text(harness, encoding="utf-8")
    result = subprocess.run(
        [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(harness_path),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_publication_requires_exact_writer_tooling_block_and_preflight() -> None:
    """The writer's top-level `tooling` block is mandatory, not optional-if-present."""
    script = _read(RELEASE_DIR / "publish-release.ps1")
    for fragment in (
        "'tooling'",
        "Assert-ExactFields $provenance.tooling @(",
        "'gh_version', 'gh_version_text', 'features', 'preflight_sha256'",
        "Assert-ExactFields $ghPreflight @(",
        "gh-preflight.json",
        "clipper-sign-response-tooling",
        "Assert-StrictTrue $ghPreflight.ok",
        "Assert-ExactFields $ghPreflight.features $toolingFeatureFlags",
        "Assert-ExactFields $provenance.tooling.features $toolingFeatureFlags",
        "$provenance.tooling.gh_version -ceq [string]$ghPreflight.gh_version",
        "$provenance.tooling.gh_version_text -ceq [string]$ghPreflight.gh_version_text",
        "Assert-Hex64 ([string]$provenance.tooling.preflight_sha256)",
        "The gh preflight evidence does not match the response provenance",
        "'--signer-workflow'",
        "'--signer-digest'",
        "'--source-ref'",
        "'--source-digest'",
        "'--deny-self-hosted-runners'",
        "'--bundle'",
        "'--format'",
    ):
        assert fragment in script, fragment

    # The tooling block and each feature are strict, not coerced or optional.
    assert "$ghPreflight.features.$feature -eq $true" not in script
    assert "if ($provenance.tooling)" not in script


def test_publication_requires_every_packaged_check_and_strict_booleans() -> None:
    script = _read(RELEASE_DIR / "publish-release.ps1")

    # Missing, null, numeric or string check values must not satisfy the gate.
    assert "function Assert-StrictTrue" in script
    assert "function Assert-PackagedCheck" in script
    assert "-is [bool]" in script
    assert "$property.Value -eq $true" not in script  # only the strict helper compares
    assert "PSObject.Properties[$Name]" in script
    assert "$null -ne $property" in script
    assert "Assert-StrictTrue $packagedQa.passed" in script
    assert "-ne $false" not in script
    assert "$packagedQa.passed -eq $true" not in script

    full_block = script[script.index("$fullPackagedChecks = @("):script.index("if ($Mode -ceq 'compact')")]
    for check in (
        "install",
        "smoke_test",
        "uninstall",
        "payload_parity",
        "launcher_parity",
        "portable_parity",
        "sentinels_preserved",
    ):
        assert f"'{check}'" in full_block, check

    compact_block = script[script.index("if ($Mode -ceq 'compact')"):script.index("# The packaged report is written")]
    for check in (
        "base_authenticated",
        "compact_runtime",
        "compact_apply_relaunch",
        "automatic_full_fallback",
        "fallback_once",
        "fallback_no_manual_restart",
    ):
        assert f"'{check}'" in compact_block, check

    # The full set is mandatory for both modes; compact only adds runtime proof.
    assert compact_block.index("Assert-PackagedCheck") > 0
    assert "$BaseVersion" in compact_block
    assert "$plan.base.version" in compact_block


def test_publication_binds_packaged_report_to_plan_and_signed_artifacts() -> None:
    script = _read(RELEASE_DIR / "publish-release.ps1")
    for fragment in (
        "$packagedQa.repository -ceq $repo",
        "$packagedQa.public_key -ceq $ExpectedPublicKey",
        "$packagedQa.source_commit -ceq $SourceCommit",
        "$packagedQa.version -ceq $Version",
        "$packagedQa.mode -ceq $Mode",
        "$packagedQa.release_tag -ceq $ReleaseTag",
        "$packagedQa.installer_sha256 -ceq $artifactRecords[$installer].sha256",
        "$packagedQa.portable_sha256 -ceq $artifactRecords[$portable].sha256",
        '$packagedQa.manifest_sha256 -ceq $artifactRecords["ClipperManifest-$Version.json"].sha256',
        "$envelopeBindings",
        "Packaged QA report is missing the signed-envelope binding",
        "is not bound to the exact signed envelope",
    ):
        assert fragment in script, fragment

    # The envelope bindings are mandatory, not optional-if-present.
    assert "$claimedEnvelope" not in script
    assert "plan_sha256           = $planSha" in script
    assert "build_report_sha256   = $buildReportSha" in script
    assert "signing_report_sha256 = $signingReportSha" in script

    # Existing source, asset and digest gates must remain in force.
    for gate in (
        "Assert-PlanMatchesInputs",
        "Assert-SourceTree",
        "Assert-ReleaseChecksumSet",
        "Get-PinnedTarballNames",
        "PlanArtifactPath",
        "Draft asset digest mismatch",
        "Assert-RemoteTagCommit",
        "checksumAssets",
    ):
        assert gate in script, gate


def test_publication_requires_plan_pinned_compact_base_pins_and_qa_join() -> None:
    resolve = _read(RELEASE_DIR / "resolve-release-plan.ps1")
    # Actual plan schema: four immutable base digest pins plus version/tag.
    for pin in ("manifest_sha256", "checksums_sha256", "signature_sha256", "portable_sha256"):
        assert pin in resolve, pin
    # The plan has no base installer pin; publication must not pretend it does.
    assert "installer_sha256" not in resolve

    script = _read(RELEASE_DIR / "publish-release.ps1")
    for pin in ("manifest_sha256", "checksums_sha256", "signature_sha256", "portable_sha256"):
        assert f"$packagedQa.base_{pin} -ceq [string]$plan.base.{pin}" in script, pin
    assert "$packagedQa.base_version -ceq $BaseVersion" in script
    assert "$packagedQa.base_version -ceq [string]$plan.base.version" in script

    # The un-pinned installer digest is joined to the authenticated base report,
    # whose plan-pinned inputs are re-checked, rather than silently accepted.
    assert "Assert-Hex64 ([string]$packagedQa.base_installer_sha256)" in script
    assert "base-authenticate.json" in script
    for field in ("ok", "authenticated", "base_version", "manifest_sha256",
                  "checksums_sha256", "signature_sha256", "portable_sha256"):
        assert f"$baseAuth.{field}" in script, field
    assert "$baseAuth.installer_sha256 -ceq [string]$packagedQa.base_installer_sha256" in script

    # Compact target payload/envelope are also bound to the signed asset set,
    # and the signed base manifest is independently matched to the plan pin.
    assert '$packagedQa.payload_sha256 -ceq $artifactRecords["ClipperPayload-$Version.zip"].sha256' in script
    assert '$packagedQa.envelope_sha256 -ceq $artifactRecords["ClipperPayload-$Version.json"].sha256' in script
    assert '$artifactRecords["ClipperManifest-$BaseVersion.json"].sha256 -ceq [string]$plan.base.manifest_sha256' in script


def test_publication_requires_verified_response_provenance_and_separate_runs() -> None:
    workflow = _read(PUBLISH)
    for name in (
        "INPUT_RESPONSE_RUN_ID: ${{ github.event.inputs.response_run_id }}",
        "INPUT_BUILD_RUN_ID: ${{ github.event.inputs.build_run_id }}",
        "INPUT_REQUEST_SHA256: ${{ github.event.inputs.request_sha256 }}",
    ):
        assert name in workflow, name

    publish = _job_block(workflow, "publish")
    verify_at = publish.index(
        "Verify published signing response run and artifact API identity"
    )
    download_at = publish.index("Download the exact signing response and request artifacts")
    script_at = publish.index("Verify provenance, digests and publish the exact draft")
    assert verify_at < download_at < script_at

    script = _read(RELEASE_DIR / "publish-release.ps1")
    for fragment in (
        "response-provenance.json",
        "clipper-sign-response-$BuildRunId-1",
        "clipper-sign-request-$BuildRunId-1",
        "$ResponseRunId -cne $BuildRunId",
        "Assert-ExactFields $provenance",
        "response-provenance.json.original_build",
        "response-provenance.json.request",
        "response-provenance.json.response",
        "response-provenance.json.unsigned",
        "response-provenance.json.release",
        "response-provenance.json.qa",
        "response-provenance.json.checks",
        "response-provenance.json.attestation",
        "response-provenance.json.environment_protection",
        "response-provenance.json.deployment",
        "$provenance.status -ceq 'verified'",
        "$provenance.original_build.run_id -ceq $BuildRunId",
        "$provenance.original_build.actor",
        "$provenance.original_build.triggering_actor",
        "$provenance.original_build.display_title",
        "$responseRun.display_title -ceq $expectedResponseTitle",
        "$provenance.original_build.sign_request_job_id",
        "$provenance.request.request_id -ceq $RequestSha256",
        "$provenance.request.archive_digest_verified",
        "Assert-StrictTrue $provenance.request.attestation_verified",
        "$provenance.response.run_id -ceq $ResponseRunId",
        "$provenance.response.dispatch_sha -ceq $SourceCommit",
        "$provenance.unsigned.artifact_name",
        "Assert-StrictTrue $record.present",
        "Assert-StrictTrue $record.passed",
        "$provenance.signed_outputs.PSObject.Properties",
        "$provenance.runtime_proof -ceq 'pending'",
        "$plan.run_id -ceq $BuildRunId",
    ):
        assert fragment in script, fragment

    # The publisher never trusts a reconstruction: a `partial` provenance status,
    # a different original build, or a different response run is refused.
    assert "$provenance.status -ceq 'verified'" in script
    assert "'partial'" not in script.split("$provenance.status")[1].split("\n")[0]
    assert "not_verified" not in script


def test_publication_requires_all_response_checks_attestation_and_deployment() -> None:
    script = _read(RELEASE_DIR / "publish-release.ps1")
    response = _read(WORKFLOWS / "release-sign-response.yml")

    checks = (
        "original_run",
        "sign_request_job",
        "request_artifact",
        "request_sha256",
        "request_archive_digest",
        "attestation_signature",
        "attestation_environment",
        "deployment_record",
        "deployment_status",
        "environment_protection",
        "unsigned_metadata",
        "unsigned_artifact",
        "plan",
        "build_report",
        "checksums",
        "source_tree",
        "signature_import",
        "checksums_sha_binding",
        "static_qa",
        "packaged_qa",
    )
    # The response writes this exact map; the publisher requires the same keys.
    for name in checks:
        assert re.search(rf"(?m)^\s+{name}\s*=", response), name
        assert f"'{name}'" in script, name
    assert "foreach ($checkName in $expectedChecks)" in script
    assert "Assert-StrictTrue $provenance.checks.$checkName" in script
    assert "a rewritten status cannot hide a failed or missing check" in script

    for fragment in (
        "$attestationVerification.deployment_environment -ceq 'clipper-release-sign-request'",
        "attestation-verification.json",
        "$provenance.attestation.signature_verified",
        "$provenance.attestation.environment_verified",
        "$provenance.attestation.certificate_sha256",
        "$provenance.attestation.runner_environment",
        "$provenance.attestation.source_repository_digest",
        "$provenance.attestation.build_signer_digest",
        "$provenance.attestation.source_repository_ref",
        "$provenance.attestation.evidence_sha256",
        "$environmentProtection.required_reviewers -eq 0",
        "$environmentProtection.prevent_self_review",
        "$environmentProtection.can_admins_bypass",
        "$environmentProtection.protected_branches",
        "$environmentProtection.custom_branch_policies",
        "$environmentProtection.branch_policy_name -ceq 'main'",
        "$environmentProtection.branch_policy_type -ceq 'branch'",
        "$environmentProtection.protection_rule_types",
        "branch-only single-maintainer policy",
        "$allowedRuleTypes = @('branch_policy', 'wait_timer')",
        "environment-protection.json",
        "$provenance.environment_protection.verified",
        "$provenance.environment_protection.evidence_sha256",
        "deployment-selection.json",
        "deployment-proof.json",
        "$deploymentSelection.job_id -ceq [string]$provenance.original_build.sign_request_job_id",
        "$deploymentProof.status_state -ceq 'success'",
        "$deploymentProof.status_url",
        "$provenance.deployment.verified",
        "$provenance.deployment.job_id -ceq [string]$provenance.original_build.sign_request_job_id",
        "$provenance.deployment.selection_sha256",
        "$provenance.deployment.proof_sha256",
        "The environment protection evidence does not match the response provenance",
        "The deployment selection evidence does not match the response provenance",
        "The deployment proof evidence does not match the response provenance",
    ):
        assert fragment in script, fragment

    # The current response source records these structured fields; publication
    # must not silently accept a partial/not_verified provenance that omits them.
    for field in (
        "attestation",
        "environment_protection",
        "deployment",
        "runtime_proof",
        "sign_request_job_id",
        "archive_digest_verified",
        "attestation_environment",
        "deployment_record",
        "deployment_status",
    ):
        assert field in response, field
        assert field in script, field


def test_publisher_allowlists_track_actual_writer_shapes() -> None:
    """The publisher's exact allowlists must equal the shapes actually written.

    Every writer/reader pair is extracted from the live source instead of a
    hardcoded expected list, so the synthetic suite fails whenever either side
    drifts (for example, a response check added without a publisher allowlist
    entry).
    """
    response = _read(WORKFLOWS / "release-sign-response.yml")
    validator = _read(RELEASE_DIR / "read-sign-request.ps1")
    publisher = _read(RELEASE_DIR / "publish-release.ps1")

    response_checks = _ordered_map_keys(response, "$checks = [ordered]@{")
    publisher_checks = _quoted_list(publisher, "$expectedChecks = @(")
    assert sorted(publisher_checks) == sorted(response_checks)
    assert "tooling_preflight" in response_checks

    # The top-level provenance allowlist must equal the actual writer. This
    # catches a real missing writer block (for example `tooling`) rather than
    # accepting it as an optional extra or ignoring an unexpected field.
    provenance_writer = _top_level_ordered_map_keys(
        response, "$provenance = [ordered]@{"
    )
    provenance_reader = _quoted_list(
        publisher, "Assert-ExactFields $provenance @("
    )
    assert sorted(provenance_reader) == sorted(provenance_writer)
    assert "tooling" in provenance_writer

    tooling_writer = _ordered_map_keys(response, "tooling         = [ordered]@{")
    tooling_reader = _quoted_list(
        publisher, "Assert-ExactFields $provenance.tooling @("
    )
    assert sorted(tooling_reader) == sorted(tooling_writer)
    assert sorted(tooling_writer) == [
        "features",
        "gh_version",
        "gh_version_text",
        "preflight_sha256",
    ]

    preflight_writer = _ordered_map_keys(response, "$preflight = [ordered]@{")
    preflight_reader = _quoted_list(
        publisher, "Assert-ExactFields $ghPreflight @("
    )
    assert sorted(preflight_reader) == sorted(preflight_writer)
    assert "features" in preflight_writer

    attestation_writer = _ordered_map_keys(
        validator,
        "$verification = [ordered]@{",
        start=validator.index("if ($Stage -ceq 'attestation')"),
    )
    attestation_reader = _quoted_list(
        publisher, "Assert-ExactFields $attestationVerification @("
    )
    assert sorted(attestation_reader) == sorted(attestation_writer)
    for key in (
        "deployment_environment_oid",
        "deployment_environment_source",
        "source_repository_uri",
        "subject_alternative_name",
    ):
        assert key in attestation_writer

    environment_writer = _ordered_map_keys(
        validator,
        "$verification = [ordered]@{",
        start=validator.index("if ($Stage -ceq 'environment')"),
    )
    environment_reader = _quoted_list(
        publisher, "Assert-ExactFields $environmentProtection @("
    )
    assert sorted(environment_reader) == sorted(environment_writer)
    assert "protection_rule_types" in environment_writer

    for writer_marker, reader_marker, must_include in (
        (
            "original_build  = [ordered]@{",
            "Assert-ExactFields $provenance.original_build @(",
            ("actor", "triggering_actor", "display_title"),
        ),
        (
            "environment_protection = [ordered]@{",
            "Assert-ExactFields $provenance.environment_protection @(",
            ("protection_rule_types",),
        ),
    ):
        written = _ordered_map_keys(response, writer_marker)
        required = _quoted_list(publisher, reader_marker)
        assert sorted(required) == sorted(written)
        for key in must_include:
            assert key in written, key


def test_publication_binds_request_checksum_plan_build_signature_and_manifest_digests() -> None:
    script = _read(RELEASE_DIR / "publish-release.ps1")
    for fragment in (
        "request.json raw bytes do not match request_sha256",
        "The request checksum member does not match checksums_sha256",
        "The request checksum member size does not match",
        "The request attestation bundle does not match the response provenance",
        "The signed checksum bytes do not match the exact request checksum bytes",
        "The signed checksum size does not match the exact request checksum size",
        "The signed plan does not match the response provenance plan digest",
        "The signed build report does not match the response provenance build digest",
        "The signed plan does not match the request plan digest",
        "The signed build report does not match the request build digest",
        "The signed release plan does not match the immutable release-plan artifact",
        "$signingReport.checksums_sha256 -ceq $checksumsSha",
        "$signaturePath",
        "$provenance.release.signature_sha256",
        "The signature file does not match the signing report",
        "The attestation evidence does not match the response provenance",
        "Signed static QA is not bound to this signature",
        "The response provenance signed outputs do not name exactly the signed artifact set",
        "Response provenance digest for '$name' does not match the signed output",
        "Response provenance size for '$name' does not match the signed output",
        "Packaged QA target manifest digest does not match the signed artifact",
        "The signed base manifest does not match the signed plan base pin",
        "The static QA report does not match the response provenance",
        "The packaged QA report does not match the response provenance",
        "Assert-ExactFields $signingReport",
        "$signingReport.key_interface -ceq 'detached-signature-import'",
        "$signingReport.key_source -ceq 'external-detached'",
        "Assert-StrictTrue $signingReport.signed",
        "request_artifact_digest",
        "response_run_id",
        "request_sha256",
    ):
        assert fragment in script, fragment

    # Request/checksum/plan/build/signing/manifest digests are required, never
    # optional-if-present evidence.
    assert "$claimedEnvelope" not in script
    assert "Assert-ExactFields $claimed.Value @('sha256', 'bytes')" in script


def test_publication_proves_read_only_response_permissions_from_trusted_source() -> None:
    script = _read(RELEASE_DIR / "publish-release.ps1")
    for fragment in (
        "release-sign-response.yml",
        "The release-sign-response workflow at the trusted source is not exactly read-only.",
        "deterministic response run title",
        "run-name: Clipper release response ${{ inputs.build_run_id }} ${{ inputs.request_sha256 }}",
        "contents: read",
        "actions: read",
        "attestations: read",
        "contents: write",
        "CLIPPER_SIGNING_KEY",
        "secrets.",
        "read-sign-request.ps1",
        "import-checksum-signature.ps1",
        "new-sign-request.ps1",
    ):
        assert fragment in script, fragment

    response = _read(WORKFLOWS / "release-sign-response.yml")
    assert "permissions:\n  contents: read\n  actions: read\n  attestations: read" in response
    assert "contents: write" not in response

    # Publication only needs write permission for the release endpoint. No
    # workflow, script or environment in this chain reads a signing key.
    workflow = _read(PUBLISH)
    publish = _job_block(workflow, "publish")
    assert "contents: write" in publish
    assert "CLIPPER_SIGNING_KEY" not in publish
    assert "secrets." not in publish


def test_publication_refuses_existing_release_and_tampered_assets() -> None:
    script = _read(RELEASE_DIR / "publish-release.ps1")
    for fragment in (
        "Release $ReleaseTag already exists (HTTP $releaseStatus); refusing to overwrite it.",
        "Remote tag $ReleaseTag resolves to $tagSha, not $SourceCommit. Refusing to publish.",
        "Assert-RemoteTagCommit",
        "Assert-True ($releaseStatus -eq 404)",
        "Draft asset digest mismatch",
        "The draft asset set does not match the signed asset set.",
        "The signed release directory is not exactly the expected signed artifact set",
        "A private-key-like file is inside the signed bundle",
    ):
        assert fragment in script, fragment
    for forbidden in ("--clobber", "git tag", "release delete"):
        assert forbidden not in script, forbidden


def test_publication_contract_matches_actual_response_outputs() -> None:
    response = _read(WORKFLOWS / "release-sign-response.yml")
    publish = _read(PUBLISH)
    script = _read(RELEASE_DIR / "publish-release.ps1")

    # Artifact names come from the response workflow, not a parallel guess.
    for name in (
        "clipper-sign-response-${{ github.event.inputs.build_run_id }}-1",
        "clipper-${{ steps.read-request.outputs.version }}-${{ steps.read-request.outputs.mode }}-signed",
        "clipper-${{ steps.read-request.outputs.version }}-${{ steps.read-request.outputs.mode }}-qa",
        "clipper-${{ steps.read-request.outputs.version }}-${{ steps.read-request.outputs.mode }}-qa-packaged",
        "clipper-release-plan",
    ):
        assert name in response, name
    assert "clipper-sign-response-${{ github.event.inputs.build_run_id }}-1" in publish
    for suffix in ("signed", "qa", "qa-packaged"):
        assert (
            "RESPONSE_"
            + ("SIGNED" if suffix == "signed" else "STATIC_QA" if suffix == "qa" else "PACKAGED_QA")
            + "_ARTIFACT: clipper-${{ github.event.inputs.version }}-${{ github.event.inputs.mode }}-"
            + suffix
        ) in publish, suffix

    # Every field the publisher requires is written by the response provenance
    # record; the publisher adds no parallel schema.
    for field in (
        "original_build",
        "request_id",
        "attestation_bundle",
        "attestation_bundle_sha256",
        "attestation_verified",
        "attestation_evidence_sha256",
        "unsigned",
        "signed_outputs",
        "plan_sha256",
        "build_report_sha256",
        "checksums_name",
        "checksums_size",
        "checksums_sha256",
        "signature_file",
        "signature_sha256",
        "attestation",
        "environment_protection",
        "deployment",
        "checks",
        "runtime_proof",
        "sign_request_job_id",
        "archive_digest_verified",
        "static",
        "packaged",
    ):
        assert field in response, field
        assert field in script, field

    # The publisher accepts only the response's strict `verified` status.
    assert "'verified'" in response
    assert "$provenance.status -ceq 'verified'" in script


def test_no_key_docs_describe_unprovisioned_response_approval() -> None:
    docs = _read(ROOT / "docs" / "RELEASE_AUTOMATION.md")
    lowered = docs.lower()
    for fragment in (
        "no signing key",
        "approved outbound local signer",
        "separate response approval",
        "no broker permissions",
        "actual setup remains unprovisioned",
        "no user key steps",
        "no secret fallback",
        "no github cli command",
        "cloud service signs",
        "attestation certificate",
        "deployment",
        "checks",
    ):
        assert fragment in lowered, fragment
    assert "CLIPPER_SIGNING_ENVIRONMENT_READY" not in docs
    assert "CLIPPER_SIGNING_KEY" not in docs
    assert "CLIPPER_REQUEST_ENVIRONMENT_READY" not in docs
    assert "release-sign-response.yml" in docs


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
    assert "CLIPPER_RELEASE_MAINTAINER" in docs
    assert "CLIPPER_PUBLICATION_ENVIRONMENT_READY" in docs
    assert "CLIPPER_SIGNING_ENVIRONMENT_READY" not in docs
    assert "auto-creat" in docs
    assert "Packaged QA harness" in docs
    assert "release-sign-response.yml" in docs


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
    gate = _job_block(future, "sign-request-gate")
    assert "CLIPPER_RELEASE_MAINTAINER" in gate
    assert "DISPATCH_NONCE" in gate
    request = _job_block(future, "sign-request")
    assert "vars.CLIPPER_RELEASE_MAINTAINER != ''" in request
    publish = _read(PUBLISH)
    assert "CLIPPER_PUBLICATION_ENVIRONMENT_READY" in _job_block(publish, "publish")
    # The workflow must not claim that an environment name is itself protection.
    assert "Environment names are not a protection boundary" in future
    assert "An environment name is not a protection boundary" in publish
