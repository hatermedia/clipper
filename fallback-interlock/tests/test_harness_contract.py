"""Self-checks for this harness.

These assertions are deliberately static (source text, workflow text, claim
layout). They guard the harness itself; the behavioural evidence lives in the
installer-marked modules, which assert process exit codes and file bytes.
"""

from __future__ import annotations

import os

import pytest

import build_fixture
import harness

WORKFLOW = harness.QA_ROOT / ".github" / "workflows" / "fallback-interlock-qa.yml"


def test_extraction_matches_the_documented_interlock(env):
    blocks = build_fixture.extract(env.nsi)
    assert blocks["defines"] == build_fixture.REQUIRED_DEFINES
    assert tuple(blocks["variables"]) == build_fixture.REQUIRED_VARS
    assert "TxClaimEncoding" in blocks["variables"]
    assert set(blocks["macros"]) == set(build_fixture.REQUIRED_MACROS)
    assert set(blocks["functions"]) == set(build_fixture.REQUIRED_FUNCTIONS)
    assert "ClaimLine" in blocks["_bodies"]
    assert "DetectTransactionClaimEncoding" in blocks["_bodies"]
    assert all(value for value in blocks["_bodies"].values())


def test_fixture_embeds_the_candidate_blocks_verbatim(env):
    if not env.makensis:
        pytest.skip("makensis unavailable; the fixture-interlock job preflights NSIS")
    built = env.build(transaction_root=str(env.work / "contract-root"))
    script = built.script.read_text(encoding="utf-8")
    blocks = build_fixture.extract(env.nsi)
    for name, body in blocks["_bodies"].items():
        assert body in script, f"extracted block {name} is not byte-identical in the fixture"
    assert built.provenance["source_nsi_sha256"] == blocks["source_nsi_sha256"]
    assert built.provenance["fixture_exe_sha256"]
    assert built.provenance["fixture_exe_bytes"] > 0


def test_production_gate_is_switch_off_by_default(env):
    blocks = build_fixture.extract(env.nsi)
    gate = blocks["production_gate"]
    assert gate["switch_present"] is True
    assert gate["define_guarded_by_switch"] is True
    assert gate["default_off"] is True, (
        "packaging/build_installer.ps1 no longer keeps CLIPPER_SETUP_INTERLOCK "
        "behind an off-by-default switch; re-baseline this lane"
    )
    assert gate["helper_claim_guard"] is True, (
        "the build's -SetupInterlock guard no longer sees the claim helper"
    )
    assert gate["version_marker_present"] is True
    text = env.nsi.read_text(encoding="utf-8")
    assert 'GetOptions $R0 "/CLIPPERROOT"' not in text
    assert '!error "CLIPPER_SETUP_INTERLOCK requires TRANSACTION_ROOT' in text

    from clipper import update_manifest

    assert update_manifest.SETUP_INTERLOCK_PROTOCOL == 1
    assert update_manifest.SETUP_INTERLOCK_MARKER == "ClipperSetupInterlockProtocol1"


def test_source_order_is_lock_claim_target_payload_complete(env):
    text = env.nsi.read_text(encoding="utf-8")
    assert text.index("Call PrepareTransactionInterlock") < text.index("Call ResolveOldInstall")
    assert text.index("Call AssertTransactionClaim") < text.index("Call CloseClipper")
    assert text.index("Call CloseClipper") < text.index('File /r "desktop-dist\\Clipper\\*.*"')
    assert text.index("Call CompleteTransactionInterlock") < text.index("Goto interlock_done")
    assert 'Delete "$TxLockRoot' not in text
    for exit_code in ("SetErrorLevel 6", "SetErrorLevel 7", "SetErrorLevel 8"):
        assert exit_code in text
    claim = text[text.index("Function AssertTransactionClaim") :]
    claim = claim[: claim.index("FunctionEnd")]
    assert "Call DetectTransactionClaimEncoding" in claim
    assert claim.count("!insertmacro ClaimLine") == 8


def test_claim_writer_defaults_to_utf16le_without_bom():
    data = harness.claim_bytes(
        installer_sha="a" * 64,
        envelope_sha="b" * 64,
        install_root=r"C:\Clipper",
        transaction_root=r"C:\State",
    )
    assert not data.startswith(b"\xef\xbb\xbf")
    assert not data.startswith(b"\xff\xfe")
    text = data.decode("utf-16-le")
    assert text.count("\r\n") == 8
    assert text.endswith("\r\n")
    lines = text.split("\r\n")
    assert lines[0] == "clipper-setup-claim/1"
    assert len(lines[1]) == 32


def test_claim_writer_ascii_compat_and_unicode_refusal():
    data = harness.claim_bytes(
        encoding="ascii",
        installer_sha="a" * 64,
        envelope_sha="b" * 64,
        install_root=r"C:\Clipper",
        transaction_root=r"C:\State",
    )
    assert data.decode("ascii").split("\r\n")[0] == "clipper-setup-claim/1"

    with pytest.raises(ValueError):
        harness.claim_bytes(
            encoding="ascii",
            installer_sha="a" * 64,
            envelope_sha="b" * 64,
            install_root="C:\\Clipper-æ—¥æœ¬èªž",
            transaction_root=r"C:\State",
        )


def test_workflow_is_exact_uniquely_named_read_only_and_hosted_only():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "RUNNER_ENVIRONMENT -ne 'github-hosted'" in text
    assert "contents: read" in text
    assert "actions: read" in text
    assert "persist-credentials: false" in text
    # Exact, uniquely named QA ref only. A `qa/**` or wildcard trigger is refused.
    assert "- 'qa/fallback-interlock-8b978b8-20261211T0613'" in text
    assert "- 'qa/fallback-interlock-*'" not in text
    assert "qa/**" not in text
    assert "GITHUB_REF_NAME -cne 'qa/fallback-interlock-8b978b8-20261211T0613'" in text
    # The UI workflow is not part of the candidate and must not ride this branch.
    assert "updater-ui-qa" not in text
    assert "updater-ui" not in text
    assert "pull_request_target" not in text
    assert "secrets." not in text
    assert "build_installer.ps1" not in text
    # The generated-helper lane must be a separate recorded exit.
    assert "product-helper.exit" in text
    assert "test_product_helper.py" in text


def test_preflight_accepts_windows_powershell_51_function_form():
    # Windows PowerShell 5.1 ships Get-FileHash as a function from
    # Microsoft.PowerShell.Utility. Restricting the lookup to -CommandType
    # Cmdlet hid it even after the PSModulePath fix (run 48624310199), so the
    # probe must resolve the command untyped and validate the returned type.
    probe = harness._PREFLIGHT_PROBE
    assert "Get-Command Get-FileHash -ErrorAction Stop" in probe
    assert "-CommandType Cmdlet" not in probe
    assert "command_type = [string]$command.CommandType" in probe
    from pathlib import Path

    source = Path(harness.__file__).read_text(encoding="utf-8")
    assert 'command_type not in ("Function", "Cmdlet")' in source


def test_workflow_preflights_the_absolute_powershell_51_launcher():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "Preflight Windows PowerShell 5.1 launcher" in text
    assert "harness.powershell_preflight()" in text
    assert "powershell-launcher.json" in text
    # The step-level pin was applied before pwsh started and did not survive
    # into the pwsh -> python -> powershell.exe grandchild. It must not come
    # back as a substitute for the Python-boundary launcher.
    assert (
        "PSModulePath: 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\Modules'"
        not in text
    )
    # The preflight is a hard gate. Only the separate diagnostic step before it
    # is allowed to continue on error.
    preflight = text.split("Preflight Windows PowerShell 5.1 launcher", 1)[1]
    preflight = preflight.split("- name:", 1)[0]
    assert "continue-on-error" not in preflight


def test_launcher_resolves_absolute_powershell_and_builtin_utility():
    if os.name != "nt":
        pytest.skip("Windows-only launcher")
    executable = harness.resolve_powershell_executable()
    assert executable.is_absolute()
    assert executable.name.lower() == "powershell.exe"
    modules = harness.builtin_module_path(executable)
    manifest = (
        modules
        / "Microsoft.PowerShell.Utility"
        / "Microsoft.PowerShell.Utility.psd1"
    )
    assert manifest.is_file(), (
        "the direct Windows PowerShell 5.1 path must carry the real built-in "
        f"Microsoft.PowerShell.Utility manifest; missing {manifest}"
    )


def test_spec_helper_hold_happens_while_the_byte_lock_is_held():
    text = harness.HELPER_SPEC.read_text(encoding="utf-8")
    hold = text.index("helper-hold.flag")
    unlock = text.index("$stream.Unlock(0, 1)")
    start = text.index("Start-Process -FilePath $Installer")
    # The FileStream.Lock interop test waits for the hold flag and then asserts
    # that Python cannot take the byte. The flag must therefore be written
    # before the finally-block unlock, while the normal path still releases the
    # lock before Start-Process.
    assert hold < unlock < start
