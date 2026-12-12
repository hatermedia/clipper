"""Static contracts for the request-only outbound signing phase.

These tests inspect the workflow and the request generator source. They never
build, sign, install, publish, contact GitHub, execute an artifact or read a
real key. The signed-QA job is intentionally preserved outside this workflow
for the later response wave; this file only covers the request producer.
"""

from __future__ import annotations

import ast
import json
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

DISPATCH_TITLE = "Clipper release request ${{ inputs.dispatch_nonce }}"
NONCE_RE = "^[0-9a-f]{32}$"
LOGIN_RE = "^[A-Za-z0-9]+(-[A-Za-z0-9]+)*$"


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


def _request_map(script: str) -> str:
    match = re.search(r"\$request = \[ordered\]@\{(.*?)\n\}", script, re.S)
    assert match, "the request shape is not a flat ordered map"
    return match.group(1)


def _workflow_input_names(workflow: str) -> list[str]:
    match = re.search(r"(?ms)^  workflow_dispatch:\n    inputs:\n(.*?)^permissions:", workflow)
    assert match, "the workflow_dispatch inputs block is missing"
    return re.findall(r"(?m)^      ([a-z0-9_]+):$", match.group(1))


def _preflight_python(workflow: str) -> str:
    step = _step_run(workflow, "Preflight the exact protected request environment metadata")
    start = step.index("<<'PY'\n") + len("<<'PY'\n")
    end = step.index("\nPY", start)
    return step[start:end]


RUN_IDENTITY_BEGIN = "# clipper-release-run-identity:begin"
RUN_IDENTITY_END = "# clipper-release-run-identity:end"
LIVE_RUN_ID = "48889983778"
LIVE_SHA = "8c1d3d76a9e45c5ebc2a48b146ffcc77423336af"
LIVE_NONCE = "0123456789abcdef0123456789abcdef"
LIVE_MAINTAINER = "hatermedia"
LIVE_WORKFLOW_ID = 123456789
CANONICAL_WORKFLOW_PATH = ".github/workflows/release-future.yml"


def _run_identity_predicate(workflow: str) -> str:
    """Return the exact PowerShell predicate embedded in the workflow step."""
    step = _step_run(workflow, "Assert exact immutable run title and authorized maintainer")
    start = step.index(RUN_IDENTITY_BEGIN) + len(RUN_IDENTITY_BEGIN)
    end = step.index(RUN_IDENTITY_END, start)
    predicate = step[start:end].strip("\n")
    assert "run.workflow_id" in predicate
    assert "workflow.id" in predicate
    return predicate


def _powershell_executable() -> str | None:
    for name in ("pwsh", "pwsh.exe", "powershell", "powershell.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _invoke_identity_predicate(
    executable: str,
    predicate: str,
    run: dict,
    workflow: dict,
    *,
    nonce: str = LIVE_NONCE,
    maintainer: str = LIVE_MAINTAINER,
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment.update(
        {
            "EXPECTED_DISPATCH_NONCE": nonce,
            "EXPECTED_MAINTAINER": maintainer,
            "GITHUB_RUN_ID": LIVE_RUN_ID,
            "GITHUB_SHA": LIVE_SHA,
            "GITHUB_REPOSITORY": "hatermedia/clipper",
            "CLIPPER_TEST_RUN_JSON": json.dumps(run),
            "CLIPPER_TEST_WORKFLOW_JSON": json.dumps(workflow),
        }
    )
    command = [executable, "-NoProfile", "-NonInteractive"]
    if Path(executable).name.lower().startswith("powershell"):
        command.extend(["-ExecutionPolicy", "Bypass"])
    command.extend(
        [
            "-Command",
            "$ErrorActionPreference = 'Stop'\n"
            "$run = $env:CLIPPER_TEST_RUN_JSON | ConvertFrom-Json\n"
            "$workflow = $env:CLIPPER_TEST_WORKFLOW_JSON | ConvertFrom-Json\n"
            f"{predicate}\n"
            "Write-Output 'ACCEPTED'\n",
        ]
    )
    return subprocess.run(command, capture_output=True, text=True, env=environment)


def _live_shape_run() -> dict:
    # Live 0.9.14 shape: `run.name` and `run.display_title` are both the
    # run-name title, while `workflow_id`/`path` identify the workflow.
    title = f"Clipper release request {LIVE_NONCE}"
    return {
        "id": int(LIVE_RUN_ID),
        "name": title,
        "display_title": title,
        "event": "workflow_dispatch",
        "run_attempt": 1,
        "previous_attempt_url": None,
        "head_branch": "main",
        "head_sha": LIVE_SHA,
        "repository": {"full_name": "hatermedia/clipper"},
        "actor": {"login": LIVE_MAINTAINER},
        "triggering_actor": {"login": "HaterMedia"},
        "workflow_id": LIVE_WORKFLOW_ID,
        "path": f"{CANONICAL_WORKFLOW_PATH}@refs/heads/main",
    }


def _live_shape_workflow() -> dict:
    return {
        "id": LIVE_WORKFLOW_ID,
        "name": "release-future",
        "path": CANONICAL_WORKFLOW_PATH,
        "state": "active",
    }


def test_workflow_is_request_only_and_holds_no_signing_key() -> None:
    workflow = _read(FUTURE)
    assert "\n  sign:\n" not in workflow
    assert "\n  signed-qa:\n" not in workflow
    assert "CLIPPER_SIGNING_KEY" not in workflow
    assert "secrets." not in _job_block(workflow, "sign-request")
    assert "sign-checksums.ps1" not in _job_block(workflow, "sign-request")

    request = _job_block(workflow, "sign-request")
    assert "environment:\n      name: clipper-release-sign-request" in request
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


def test_dispatch_nonce_is_required_and_sets_the_exact_run_title() -> None:
    workflow = _read(FUTURE)
    assert len(re.findall(r"(?m)^run-name:", workflow)) == 1
    assert DISPATCH_TITLE in workflow
    assert workflow.index("run-name:") < workflow.index("\non:\n")

    match = re.search(r"(?ms)^      dispatch_nonce:\n(.*?)^\npermissions:", workflow)
    assert match, "the required dispatch_nonce input is missing"
    input_block = match.group(1)
    assert "required: true" in input_block
    assert "type: string" in input_block
    assert "32 lowercase hex" in input_block
    assert "INPUT_DISPATCH_NONCE: ${{ github.event.inputs.dispatch_nonce }}" in workflow

    # The nonce is the only title component, so the broker can correlate one
    # exact immutable display_title rather than trusting a request self-claim.
    assert "dispatch_nonce" not in _request_map(_read(REQUEST_SCRIPT)).lower()
    assert "\n    run-name:" not in _job_block(workflow, "plan")
    assert "\n    run-name:" not in _job_block(workflow, "build")
    assert "\n    run-name:" not in _job_block(workflow, "sign-request")


def test_authorization_gate_pins_actor_and_rejects_readiness_variable() -> None:
    workflow = _read(FUTURE)
    gate = _job_block(workflow, "sign-request-gate")
    assert "needs: trusted-source" in gate
    assert "\n    environment:" not in gate  # the gate must not auto-create an environment
    assert "ACTOR: ${{ github.actor }}" in gate
    assert "TRIGGERING_ACTOR: ${{ github.triggering_actor }}" in gate
    assert "MAINTAINER: ${{ vars.CLIPPER_RELEASE_MAINTAINER }}" in gate
    assert "DISPATCH_NONCE: ${{ github.event.inputs.dispatch_nonce }}" in gate
    assert NONCE_RE in gate
    assert LOGIN_RE in gate
    assert "tr '[:upper:]' '[:lower:]'" in gate
    assert '"$ACTOR_LOGIN" != "$MAINTAINER_LOGIN"' in gate
    assert '"$TRIGGERING_LOGIN" != "$MAINTAINER_LOGIN"' in gate
    assert 'for IDENTITY in "$ACTOR" "$TRIGGERING_ACTOR"; do' in gate
    assert "CLIPPER_SIGN_REQUEST_ENVIRONMENT_READY" not in workflow
    # The workflow must never configure a required_reviewers rule; the separate
    # environment preflight rejects one if it exists on GitHub.
    assert "reviewers:" not in gate
    assert "clipper-release-sign-request" not in gate

    # The exact main/version/mode/first-attempt context guards remain.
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
    assert "github.run_attempt == 1" in request
    assert "github.event_name == 'workflow_dispatch'" in request
    assert "vars.CLIPPER_RELEASE_MAINTAINER != ''" in request
    assert "needs: [trusted-source, sign-request-gate]" in _job_block(workflow, "plan")
    assert "signing-gate" not in workflow


def test_workflow_dispatch_inputs_fit_the_confirmed_25_input_limit() -> None:
    inputs = _workflow_input_names(_read(FUTURE))
    assert inputs == [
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
        "dispatch_nonce",
    ]
    # GitHub raised the workflow_dispatch limit from 10 to 25 top-level inputs
    # on 2025-12-04. This workflow uses 11 and must stay within that limit.
    assert len(inputs) == 11
    assert len(inputs) <= 25


def test_environment_preflight_is_anonymous_bounded_and_before_plan() -> None:
    workflow = _read(FUTURE)
    trusted = _job_block(workflow, "trusted-source")
    assert "Preflight the exact protected request environment metadata" in trusted
    assert "\n    environment:" not in trusted
    # The actor gate itself stays free of any environment name or reference.
    assert "clipper-release-sign-request" not in _job_block(workflow, "sign-request-gate")

    step = _step_run(workflow, "Preflight the exact protected request environment metadata")
    assert "https://api.github.com/repos/hatermedia/clipper/environments/clipper-release-sign-request" in step
    assert (
        "https://api.github.com/repos/hatermedia/clipper/environments/"
        "clipper-release-sign-request/deployment-branch-policies?per_page=100"
    ) in step
    assert "curl --fail --silent --show-error" in step
    for bound in (
        "--proto '=https'",
        "--connect-timeout 5",
        "--max-time 15",
        "--max-filesize 65536",
        "--retry 1",
    ):
        assert bound in step, bound
    assert "Authorization" not in step
    assert "GH_TOKEN" not in trusted
    assert "secrets." not in trusted
    assert 'python3 - "$env_json" "$branch_json"' in step
    assert 'echo "::error::The protected request environment' in step
    assert "exit 1" in step

    # The preflight runs before plan and before the first environment reference.
    preflight = workflow.index("Preflight the exact protected request environment metadata")
    assert preflight < workflow.index("\n  plan:\n")
    assert preflight < workflow.index("\n    environment:\n")


def test_environment_preflight_refuses_missing_unprotected_or_unsupported() -> None:
    workflow = _read(FUTURE)
    code = _preflight_python(workflow)
    tree = ast.parse(code)

    refusals: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
            continue
        if not isinstance(node.exc.func, ast.Name) or node.exc.func.id != "SystemExit":
            continue
        if node.exc.args and isinstance(node.exc.args[0], ast.Constant):
            refusals.append(str(node.exc.args[0].value))

    joined = "\n".join(refusals)
    assert len(refusals) >= 10
    for fragment in (
        "exact protected request environment does not exist",
        "can_admins_bypass=false",
        "custom main-only deployment branch policy",
        "protection rules are missing",
        "unsupported protection rule",
        "must not require reviewers",
        "exactly one implicit branch_policy protection rule",
        "branch_policy protection rule must carry a positive numeric id",
        "exactly one deployment branch policy",
        "exactly one deployment branch policy entry",
        "must be the main branch",
    ):
        assert fragment in joined, fragment

    # The live public API shape is exactly one implicit branch_policy rule with
    # an id. Any additional reviewer, wait or unknown rule is refused because
    # the single rule must be branch_policy. The branch policy list is exactly
    # one branch entry named main.
    assert "if len(rules) != 1" in code
    assert 'rule_type == "required_reviewers"' in code
    assert 'rule_type != "branch_policy"' in code
    assert "type(rule_id) is not int" in code
    assert "rule_id <= 0" in code
    assert 'entry.get("type") != "branch"' in code
    assert 'entry.get("name") != "main"' in code


def test_run_metadata_binds_nonce_and_maintainer_not_the_request_claim() -> None:
    workflow = _read(FUTURE)
    request = _job_block(workflow, "sign-request")
    assert "EXPECTED_DISPATCH_NONCE: ${{ github.event.inputs.dispatch_nonce }}" in request
    assert "EXPECTED_MAINTAINER: ${{ vars.CLIPPER_RELEASE_MAINTAINER }}" in request

    meta = _step_run(workflow, "Assert exact immutable run title and authorized maintainer")
    assert "actions/runs/$($env:GITHUB_RUN_ID)" in meta
    assert '$expectedTitle = "Clipper release request $nonce"' in meta
    assert "display_title" in meta
    # The REST run `name` mirrors the configured run-name/display title, so it
    # is not a workflow identity. Identity comes from the exact canonical
    # filename endpoint's registry id and path.
    assert "run.name" not in meta
    assert "actions/workflows/release-future.yml" in meta
    assert "run.workflow_id" in meta
    assert "workflow.id" in meta
    assert "workflow.path" in meta
    assert "run.path" in meta
    assert "$canonicalWorkflowPath = '.github/workflows/release-future.yml'" in meta
    assert '"$canonicalWorkflowPath@refs/heads/main"' in meta
    assert "run.event" in meta
    assert "run.run_attempt" in meta
    assert "run.previous_attempt_url" in meta
    assert "run.head_branch" in meta
    assert "run.head_sha" in meta
    assert "run.repository.full_name" in meta
    assert "run.actor.login" in meta
    assert "run.triggering_actor.login" in meta
    assert "OrdinalIgnoreCase" in meta
    assert "Remove-Item Env:\\GH_TOKEN" in meta

    # The metadata read happens after artifact authentication and before any
    # request bytes are written.
    assert workflow.index("Authenticate exact unsigned artifact ID digest and run") < workflow.index(
        "Assert exact immutable run title and authorized maintainer"
    ) < workflow.index("Build request-only signing request")


def test_run_identity_predicate_exercises_live_shape_and_refuses_tampering() -> None:
    executable = _powershell_executable()
    if not executable:
        pytest.skip("PowerShell is required to execute the workflow identity predicate")

    predicate = _run_identity_predicate(_read(FUTURE))
    run = _live_shape_run()
    workflow = _live_shape_workflow()

    # The accepted fixture is the observed live shape, not a fixture bent to
    # match the old `run.name == 'release-future'` assumption. It must be
    # accepted via the workflow registry identity alone.
    assert run["name"] == run["display_title"] == f"Clipper release request {LIVE_NONCE}"
    assert run["name"] != "release-future"
    assert run["workflow_id"] == workflow["id"]
    accepted = _invoke_identity_predicate(executable, predicate, run, workflow)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert "ACCEPTED" in accepted.stdout

    # The canonical path may carry the exact main suffix or no suffix at all.
    unsuffixed = _live_shape_run()
    unsuffixed["path"] = CANONICAL_WORKFLOW_PATH
    accepted = _invoke_identity_predicate(executable, predicate, unsuffixed, workflow)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert "ACCEPTED" in accepted.stdout

    def set_run(key: str, value: object):
        def mutate(candidate_run: dict, candidate_workflow: dict) -> None:
            candidate_run[key] = value

        return mutate

    def set_nested(parent: str, key: str, value: object):
        def mutate(candidate_run: dict, candidate_workflow: dict) -> None:
            candidate_run[parent][key] = value

        return mutate

    def set_workflow(key: str, value: object):
        def mutate(candidate_run: dict, candidate_workflow: dict) -> None:
            candidate_workflow[key] = value

        return mutate

    mutations = [
        ("different run id", set_run("id", int(LIVE_RUN_ID) + 1)),
        ("different workflow id", set_run("workflow_id", LIVE_WORKFLOW_ID + 1)),
        ("wrong workflow path", set_run("path", ".github/workflows/release.yml@refs/heads/main")),
        ("wrong workflow path suffix", set_run("path", f"{CANONICAL_WORKFLOW_PATH}@refs/heads/dev")),
        ("wrong display title", set_run("display_title", f"Clipper release request {'f' * 32}")),
        ("wrong head sha", set_run("head_sha", "0" * 40)),
        ("wrong actor", set_nested("actor", "login", "attacker")),
        ("wrong triggering actor", set_nested("triggering_actor", "login", "attacker")),
        ("wrong attempt", set_run("run_attempt", 2)),
        ("previous attempt", set_run("previous_attempt_url", "https://api.github.com/previous")),
        ("wrong branch", set_run("head_branch", "release")),
        ("wrong repository", set_nested("repository", "full_name", "evil/clipper")),
        ("wrong event", set_run("event", "push")),
        ("wrong registry path", set_workflow("path", ".github/workflows/release.yml")),
        ("zero registry id", set_workflow("id", 0)),
    ]

    for label, mutate in mutations:
        candidate_run = _live_shape_run()
        candidate_workflow = _live_shape_workflow()
        mutate(candidate_run, candidate_workflow)
        refused = _invoke_identity_predicate(executable, predicate, candidate_run, candidate_workflow)
        assert refused.returncode != 0, f"{label} was accepted"
        assert "ACCEPTED" not in refused.stdout, label

    for label, nonce, maintainer in (
        ("short nonce", "abc", LIVE_MAINTAINER),
        ("uppercase nonce", LIVE_NONCE.upper(), LIVE_MAINTAINER),
        ("malformed maintainer", LIVE_NONCE, "not a login"),
    ):
        refused = _invoke_identity_predicate(
            executable,
            predicate,
            _live_shape_run(),
            _live_shape_workflow(),
            nonce=nonce,
            maintainer=maintainer,
        )
        assert refused.returncode != 0, f"{label} was accepted"
        assert "ACCEPTED" not in refused.stdout, label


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
    block = _request_map(script)
    keys = re.findall(r"(?m)^\s{4}([a-z][a-z0-9_]*)\s+=", block)
    assert tuple(keys) == CANONICAL_KEYS, keys
    assert len(CANONICAL_KEYS) == 18
    assert "nonce" not in block.lower()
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

    # The required command nonce is validated here but never enters the request.
    assert "INPUT_DISPATCH_NONCE" in script
    assert f"$dispatchNonce -cmatch '{NONCE_RE}'" in script
    assert "display_title" not in script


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
