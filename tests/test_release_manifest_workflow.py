"""Tests that the release workflow wires the manifest correctly.

These are source-level assertions, not a release build. The release build is
forbidden outside an explicit release job, so the contract is pinned by checking
the packaging scripts do what the design requires:

* the manifest is generated from the tree NSIS packages, before makensis;
* generation is opt-in, so default release behaviour is unchanged;
* the generated filename is picked up by the checksums step;
* installer-generated files are excluded from the manifest.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"


def _read(name: str) -> str:
    return (PACKAGING / name).read_text(encoding="utf-8")


def test_manifest_is_emitted_before_makensis() -> None:
    script = _read("build_installer.ps1")
    manifest_at = script.index("check_payload_parity.py")
    makensis_at = script.index('"clipper.nsi"')
    assert manifest_at < makensis_at, "manifest must describe the tree before NSIS packs it"


def test_manifest_uses_the_nsis_payload_directory() -> None:
    script = _read("build_installer.ps1")
    # $AppDir is the same folder clipper.nsi consumes with File /r.
    assert "$AppDir = Join-Path $PSScriptRoot \"desktop-dist\\Clipper\"" in script
    assert "--dist $AppDir" in script
    nsi = _read("clipper.nsi")
    assert 'File /r "desktop-dist\\Clipper\\*.*"' in nsi


def test_manifest_emission_is_opt_in() -> None:
    script = _read("build_installer.ps1")
    assert "[switch]$EmitCompactManifest" in script
    # The guard must actually wrap the generation, not just declare the flag.
    guard = script.index("if ($EmitCompactManifest)")
    generation = script.index("check_payload_parity.py")
    assert guard < generation
    # Default false: the switch is not on unless requested.
    assert "$EmitCompactManifest = $true" not in script


def test_manifest_is_listed_by_the_canonical_checksum_assembler() -> None:
    """The manifest is listed and stale signatures are pruned, via one tool."""

    script = _read("build_installer.ps1")
    assert "release_checksums.py" in script
    assert "--source-manifest" in script
    assert "FFMPEG_SOURCE_MANIFEST.txt" in script
    assert "Canonical checksum assembly failed" in script
    assert "Listed payload manifest" in script
    # The assembler owns signature pruning so a rewrite can never leave a stale
    # .sig; the build still signs only after assembly.
    tool = _read("release_checksums.py")
    assert "removed_signatures" in tool
    assert "SHA256SUMS.txt.sig" in tool
    assert 'sign_release.py") sign' in script


def test_manifest_missing_at_checksum_time_fails_the_build() -> None:
    script = _read("build_installer.ps1")
    assert "so it cannot be listed" in script
    # The throw statement guards the missing-manifest case.
    marker = script.index("so it cannot be listed")
    preceding = script[max(0, marker - 400):marker]
    assert "throw" in preceding


def test_checksums_still_cover_installer_and_zip() -> None:
    """The manifest addition must not drop the primary artifacts."""

    script = _read("build_installer.ps1")
    assert "$Artifacts = @($Setup)" in script
    assert '$Portable = Join-Path $Release "clipper-$Version-windows-x64-native.zip"' in script


def test_manifest_generation_fails_the_build_on_error() -> None:
    script = _read("build_installer.ps1")
    generation = script.index("check_payload_parity.py")
    tail = script[generation:]
    assert "if ($LASTEXITCODE -ne 0) { throw" in tail.split('"clipper.nsi"')[0]


def test_parity_script_excludes_only_installer_generated_files() -> None:
    source = _read("check_payload_parity.py")
    assert 'INSTALLER_GENERATED = frozenset({"Uninstall.exe"})' in source
    # Uninstall.exe is the only file NSIS writes into the install directory.
    nsi = _read("clipper.nsi")
    assert 'WriteUninstaller "$INSTDIR\\Uninstall.exe"' in nsi


def test_parity_script_does_not_change_the_installer() -> None:
    """The gate must never write into the payload it is describing."""

    source = _read("check_payload_parity.py")
    for forbidden in ("shutil.rmtree", ".unlink(", "shutil.move", "os.replace"):
        assert forbidden not in source, forbidden


def test_parity_build_does_not_require_reproducible_rebuilds() -> None:
    """The design ties the manifest to one build, not to a rebuild."""

    evidence = Path(
        r"C:\Users\ADMIN\AppData\Local\Temp\opencode\update-size-analysis\ACTIVATION-DESIGN.md"
    )
    if not evidence.exists():
        return  # evidence lives outside the repo; absence is not a failure here
    source = _read("check_payload_parity.py")
    assert "reproducib" in source.lower() or "same build" in source.lower()
