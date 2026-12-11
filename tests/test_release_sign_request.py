"""Static contracts for the request-only outbound signing phase.

These tests inspect the workflow and the request generator source. They never
build, sign, install, publish, contact GitHub, execute an artifact or read a
real key. The signed-QA job is intentionally preserved outside this workflow
for the later response wave; this file only covers the request producer.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE_DIR = ROOT / ".github" / "release"
FUTURE = WORKFLOWS / "release-future.yml"
REQUEST_SCRIPT = RELEASE_DIR / "new-sign-request.ps1"

CANONICAL_KEYS = (
    "schema",
    "kind",
    "repository",
    "source_commit",
    "workflow_path",
    "run_id",
    "run_attempt",
    "version",
    "mode",
    "release_tag",
    "public_key",
    "plan_sha256",
    "build_report_sha256",
    "unsigned_artifact_id",
    "unsigned_artifact_digest",
    "checksums_name",
    "checksums_size",
    "checksums_sha256",
)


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


def test_workflow_is_request_only_and_holds_no_signing_key() -> None:
    workflow = _read(FUTURE)
    assert "\n  sign:\n" not in workflow
    assert "\n  signed-qa:\n" not in workflow
    assert "CLIPPER_SIGNING_KEY" not in workflow
    assert "secrets." not in _job_block(workflow, "sign-request")
    assert "sign-checksums.ps1" not in _job_block(workflow, "sign-request")

    request = _job_block(workflow, "sign-request")
    assert "environment:" in request
    assert "clipper-release-sign-request" in request
    assert "contents: write" not in request
    assert "id-token: write" in request
    assert "attestations: write" in request
    assert "needs: [plan, build]" in request

    # The trusted-source, plan and launcher-aware unsigned build remain.
    build = _job_block(workflow, "build")
    assert "Build stable launcher" in build
    installer = _step_run(workflow, "Build unsigned installer with same-build manifest")
    assert "build_installer.ps1" in installer
    assert "-SigningKey" not in installer
    assert "needs: [plan, sign-request-gate]" in build
    assert "actions/checkout@" in build
    assert "ref: ${{ github.sha }}" in build


def test_readiness_gate_requires_exact_context_and_attempt_one() -> None:
    workflow = _read(FUTURE)
    gate = _job_block(workflow, "sign-request-gate")
    assert "needs: trusted-source" in gate
    assert "\n    environment:" not in gate  # the gate must not auto-create an environment
    assert "CLIPPER_SIGN_REQUEST_ENVIRONMENT_READY" in gate
    assert "clipper-release-sign-request" in gate
    assert "RUN_ATTEMPT" in gate
    assert '"$RUN_ATTEMPT" != "1"' in gate
    assert "REQUESTED_COMMIT" in gate
    assert '"$REQUESTED_COMMIT" != "$DISPATCH_SHA"' in gate
    assert "^[0-9a-f]{40}$" in gate
    assert "REQUESTED_VERSION" in gate
    assert "^[0-9]+\\.[0-9]+\\.[0-9]+$" in gate
    assert "REQUESTED_RELEASE_TAG" in gate
    assert '"$REQUESTED_RELEASE_TAG" != "v$REQUESTED_VERSION"' in gate
    assert "refs/heads/main" in gate
    assert "exit 1" in gate

    request = _job_block(workflow, "sign-request")
    assert "vars.CLIPPER_SIGN_REQUEST_ENVIRONMENT_READY == 'true'" in request
    assert "github.run_attempt == 1" in request
    assert "needs: [trusted-source, sign-request-gate]" in _job_block(workflow, "plan")
    assert "signing-gate" not in workflow


def test_request_binds_exact_unsigned_artifact_upload_id_and_digest() -> None:
    workflow = _read(FUTURE)
    build = _job_block(workflow, "build")
    assert "unsigned_artifact_id: ${{ steps.upload-unsigned.outputs.artifact-id }}" in build
    assert "unsigned_artifact_digest: ${{ steps.upload-unsigned.outputs.artifact-digest }}" in build
    assert "build_report_sha256: ${{ steps.summarize-unsigned.outputs.build_report_sha256 }}" in build
    assert "id: upload-unsigned" in build
    assert "id: summarize-unsigned" in build
    assert "build_report_sha256=" in build
    assert "Get-FileHash" in build

    request = _job_block(workflow, "sign-request")
    assert "EXPECTED_UNSIGNED_ARTIFACT_ID: ${{ needs.build.outputs.unsigned_artifact_id }}" in request
    assert "EXPECTED_UNSIGNED_ARTIFACT_DIGEST: ${{ needs.build.outputs.unsigned_artifact_digest }}" in request
    assert "EXPECTED_BUILD_REPORT_SHA256: ${{ needs.build.outputs.build_report_sha256 }}" in request
    assert "ref: ${{ github.sha }}" in request
    assert "persist-credentials: false" in request

    download = _step_run(workflow, "Authenticate exact unsigned artifact ID digest and run")
    assert "actions/artifacts/$artifactId" in download
    assert "meta.digest" in download
    assert "meta.name" in download
    assert "meta.id" in download
    assert "workflow_run.id" in download
    assert "workflow_run.head_sha" in download
    assert "GITHUB_RUN_ID" in download
    assert "GITHUB_SHA" in download
    assert "Remove-Item Env:\\GH_TOKEN" in download
    artifact_download = workflow[
        workflow.index("- name: Download unsigned build artifact") :
        workflow.index("- name: Authenticate exact unsigned artifact ID digest and run")
    ]
    assert "actions/download-artifact@" in artifact_download
    assert "clipper-${{ needs.plan.outputs.version }}-${{ needs.plan.outputs.mode }}-unsigned" in artifact_download


def test_attestation_is_pinned_and_only_small_data_is_uploaded() -> None:
    workflow = _read(FUTURE)
    request = _job_block(workflow, "sign-request")

    action_refs = re.findall(r"(?m)^\s+uses: ([^\n]+)$", request)
    assert action_refs, "the request job has no actions"
    for entry in action_refs:
        assert re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}( # v[0-9.]+)?", entry), entry
    assert "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8 # v4.2.2" in request
    assert "subject-path: ${{ runner.temp }}/sign-request/request.json" in request
    assert "ATTESTATION_BUNDLE: ${{ steps.attest.outputs.bundle-path }}" in request
    assert "request.attestation.jsonl" in request
    assert "name: clipper-sign-request-${{ github.run_id }}-${{ github.run_attempt }}" in request
    assert "if-no-files-found: error" in request
    assert "retention-days: 14" in request
    assert "compression-level: 9" in request

    summarize = _step_run(workflow, "Summarize signing request")
    for name in ("request.json", "SHA256SUMS-$($env:VERSION).txt", "request.attestation.jsonl"):
        assert name in summarize, name
    assert "Request ID (SHA-256 of request.json)" in summarize


def test_request_script_has_the_exact_flat_schema() -> None:
    script = _read(REQUEST_SCRIPT)
    match = re.search(r"\$request = \[ordered\]@\{(.*?)\n\}", script, re.S)
    assert match, "the request shape is not a flat ordered map"
    block = match.group(1)
    keys = re.findall(r"(?m)^\s{4}([a-z][a-z0-9_]*)\s+=", block)
    assert tuple(keys) == CANONICAL_KEYS, keys
    assert "schema                     = 1" in block
    assert "kind                       = 'clipper-sign-request'" in block

    # Values bend only authenticated plan/build/bundle data into the request.
    for fragment in (
        'repository                 = $script:ExpectedRepository',
        "source_commit              = $SourceCommit",
        "workflow_path              = $workflowPath",
        "run_id                     = $runIdNumber",
        "run_attempt                = $runAttemptNumber",
        "release_tag                = \"v$Version\"",
        "plan_sha256                = $planSha",
        "build_report_sha256        = $buildReportSha",
        "unsigned_artifact_id       = $unsignedArtifactIdNumber",
        "unsigned_artifact_digest   = $unsignedArtifactDigest",
        "checksums_name             = $checksumsName",
        "checksums_size             = $checksumsSize",
        "checksums_sha256           = $checksumsSha256",
    ):
        assert fragment in block, fragment

    assert "request_id" not in keys
    assert "$requestId = Get-Sha256 $requestPath" in script
    assert 'Add-Content -Path $env:GITHUB_OUTPUT -Value "request_id=$requestId"' in script
    # Numeric run/artifact IDs and the bare digest match the local verifier schema.
    assert "$unsignedArtifactIdNumber = [long]$unsignedArtifactId" in script
    assert "$runIdNumber = [long]$runId" in script
    assert "$runAttemptNumber = [long]$runAttempt" in script
    assert '$unsignedArtifactDigest = $Matches[1]' in script
    assert '$unsignedArtifactDigest = "sha256:' not in script
    assert "$checksumsSize -ge 1 -and $checksumsSize -le 65536" in script


def test_request_script_authenticates_plan_build_manifest_and_signed_input() -> None:
    script = _read(REQUEST_SCRIPT)
    assert "Assert-ReleaseContext -ForbidSigningKey" in script
    assert "CLIPPER_SIGNING_KEY" not in script
    assert "Assert-PlanMatchesInputs" in script
    assert "Get-Sha256 $PlanPath" in script
    assert "$buildReportSha -ceq $ExpectedBuildReportSha256" in script

    # Exact main/source/workflow/workflow-run binding, first attempt only.
    assert "GITHUB_WORKFLOW_REF" in script
    assert "workflowPath = '.github/workflows/release-future.yml'" in script
    assert "@refs/heads/main" in script
    assert "$runAttempt -ceq '1'" in script
    assert "$planSha -ceq $ExpectedPlanSha256" in script
    assert "main_dispatch_sha" in script
    assert "Assert-SourceTree" in script

    # The manifest and every signed input are re-authenticated from the exact
    # versioned checksum file before any request is written.
    assert "Assert-ReleaseChecksumSet" in script
    assert "Get-PinnedTarballNames" in script
    assert '$checksumsName = "SHA256SUMS-$Version.txt"' in script
    assert "Get-Sha256 $checksumsPath" in script
    assert "Copy-Item -LiteralPath $checksumsPath -Destination $copiedChecksums" in script
    assert "(Get-Sha256 $copiedChecksums) -ceq $checksumsSha256" in script
    assert "ClipperManifest-$Version.json" in script
    assert "Get-ChildItem -LiteralPath $releaseDir -Recurse -File -Filter '*.sig'" in script
    assert "already contains a signature" in script

    # Request-only means no signing command, no key and no network execution.
    for forbidden in (
        "sign_release.py",
        "sign-checksums.ps1",
        "gh ",
        "curl",
        "Invoke-WebRequest",
        "Invoke-RestMethod",
        "Start-Process",
    ):
        assert forbidden not in script, forbidden
    for field in ("command", "script", "exec", "args", "download_url", "installer_url"):
        assert f"    {field}" not in script, field
