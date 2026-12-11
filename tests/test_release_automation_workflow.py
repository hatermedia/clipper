"""Static contracts for the future manual release automation.

These tests inspect the workflow/script source. They never build, sign, install,
publish, contact GitHub, or read a real key. Both the full-only and compact
packaged QA harnesses are committed; publication fails closed unless the report
proves every required check and exact signed evidence.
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

    assert "needs: trusted-source" in _job_block(workflow, "signing-gate")
    assert "needs: [trusted-source, signing-gate]" in _job_block(workflow, "plan")
    assert "needs: [plan, signing-gate]" in _job_block(workflow, "build")
    assert "needs: [plan, build]" in _job_block(workflow, "sign")
    assert "needs: [plan, build, sign]" in _job_block(workflow, "signed-qa")

    # Every trusted checkout uses the immutable dispatch SHA, never an input or
    # artifact-provided ref, and no checkout may persist credentials.
    checkouts = re.findall(
        r"- name: [^\n]*\n\s+uses: [^\n]+\n\s+with:\n\s+ref: ([^\n]+)\n",
        workflow,
    )
    assert len(checkouts) == 4, checkouts
    for ref in checkouts:
        assert ref.strip() == "${{ github.sha }}", ref
    assert "persist-credentials: false" in workflow
    assert "needs.plan.outputs.source_commit }}" in workflow  # env data only, not a checkout ref

    # A release commit cannot substitute the scripts that run with the signing
    # key: the plan, build, signer and QA each bind the trusted dispatch SHA.
    for step in ("Resolve and validate release plan", "Assert hosted builder, exact plan and clean source",
                 "Assert signing context and exact plan", "Assert unprivileged QA context and exact plan"):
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
    # Unprivileged preflight: read-only, no secrets, before plan/build/sign work.
    assert "contents: read" in plan
    assert "secrets." not in plan
    assert plan.index("Run pure compact QA contract shape tests") < plan.index(
        "Resolve and validate release plan"
    )
    # The signer job must never run harness shape tests next to the signing key.
    sign = _job_block(workflow, "sign")
    assert "Test-CompactContract.ps1" not in sign
    assert "test_contract_shapes.py" not in sign
    assert "qa_tools" not in sign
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


def test_signed_qa_is_unprivileged_and_runs_real_packaged_qa() -> None:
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
    base_download = qa.index("- name: Download exact public compact base assets for packaged QA")
    packaged = qa.index("- name: Run packaged QA harness")
    packaged_upload = qa.index("- name: Upload packaged QA report")
    summary = qa.index("- name: Summarize signed QA")
    assert static_upload < base_download < packaged < packaged_upload < summary

    download = _step_run(workflow, "Download exact public compact base assets for packaged QA")
    assert "if: needs.plan.outputs.mode == 'compact'" in qa
    assert "GH_TOKEN: ${{ github.token }}" in qa
    assert "gh release download" in download
    assert "Remove-Item Env:\\GH_TOKEN" in download
    for pattern in ("ClipperSetup-", "ClipperManifest-", "SHA256SUMS-", ".sig", "windows-x64-native.zip"):
        assert pattern in download, pattern
    assert "& $harness" not in download
    assert "Expand-Archive" not in download

    hook = _step_run(workflow, "Run packaged QA harness")
    assert "qa-packaged\\run.ps1" in hook
    assert "No packaged QA harness is committed" in hook
    assert "-BaseAssetsRoot $baseRoot" in hook
    assert "-StaticQaReport" in hook
    assert "qa-packaged-report.json" in hook
    assert "Packaged QA did not pass" in hook
    for check in ("launcher_parity", "portable_parity", "sentinels_preserved"):
        assert check in hook, check
    assert "compact_runtime" in hook
    assert "base_authenticated" in hook

    upload_step = workflow[
        workflow.index("- name: Upload packaged QA report") :
        workflow.index("- name: Summarize signed QA")
    ]
    assert "if: always()" in upload_step
    assert "if-no-files-found: warn" in upload_step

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
