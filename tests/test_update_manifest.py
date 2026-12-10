"""Tests for the manifest-driven compact-update mechanism.

Synthetic, disposable fixtures only. No real release artifacts, no user files,
no installation is read or written.
"""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path

import pytest

from clipper import update_manifest as um

ROOT = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
def _write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture()
def trees(tmp_path: Path):
    """A modelled base release payload, its installed copy, and a target payload.

    ``Uninstall.exe`` exists only in the *installed* tree, because NSIS generates
    it at install time and no manifest ever lists it. That is exactly the case
    the real 0.9.7 -> 0.9.8 diff has to tolerate.
    """

    base = tmp_path / "base"
    install = tmp_path / "install"
    target = tmp_path / "target"

    # Base release payload (what a manifest describes).
    _write(base, "Clipper.exe", b"BASE-EXE" * 100)
    _write(base, "_internal/unchanged.dll", b"STABLE" * 200)
    _write(base, "_internal/changed.pyd", b"OLD" * 50)
    _write(base, "_internal/removed.txt", b"GOING AWAY")

    # The installed tree is that payload plus installer-generated files.
    for relative, path, _size in list(um.iter_payload_tree(base)):
        _write(install, relative, path.read_bytes())
    _write(install, "Uninstall.exe", b"INSTALLER-GENERATED")

    # Target release payload.
    _write(target, "Clipper.exe", b"BASE-EXE" * 100)
    _write(target, "_internal/unchanged.dll", b"STABLE" * 200)
    _write(target, "_internal/changed.pyd", b"NEW" * 70)
    _write(target, "_internal/added.txt", b"BRAND NEW")
    return base, install, target


@pytest.fixture()
def built(tmp_path: Path, trees):
    base, install, target = trees
    base_manifest = um.build_manifest(base, "0.9.7")
    target_manifest = um.build_manifest(target, "0.9.8")
    plan = um.diff_manifests(base_manifest, target_manifest)
    archive = tmp_path / "payload.zip"
    packed = um.build_payload(target, plan, archive)
    envelope = um.payload_envelope(
        base_manifest,
        target_manifest,
        plan,
        base_version="0.9.7",
        target_version="0.9.8",
        archive_bytes=packed["archive_bytes"],
    )
    return {
        "base_payload": base,
        "base": install,
        "target": target,
        "base_manifest": base_manifest,
        "target_manifest": target_manifest,
        "plan": plan,
        "archive": archive,
        "packed": packed,
        "envelope": envelope,
    }


# --------------------------------------------------------------------------- #
# Manifest shape and determinism
# --------------------------------------------------------------------------- #
def test_manifest_is_deterministic_and_sorted(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    for name in ("zeta.txt", "alpha.txt", "mid/beta.txt"):
        _write(root, name, name.encode())

    first = um.build_manifest(root, "1.0.0")
    second = um.build_manifest(root, "1.0.0")

    assert um.canonical_manifest_bytes(first) == um.canonical_manifest_bytes(second)
    assert um.manifest_digest(first) == um.manifest_digest(second)
    paths = [entry["path"] for entry in first["files"]]
    assert paths == sorted(paths)
    assert first["file_count"] == 3
    assert first["total_bytes"] == sum(entry["size"] for entry in first["files"])


def test_manifest_has_no_host_paths_or_timestamps(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    _write(root, "a.txt", b"a")
    manifest = um.build_manifest(root, "1.0.0")
    text = um.canonical_manifest_bytes(manifest).decode()
    assert str(tmp_path) not in text
    assert "mtime" not in text
    assert "timestamp" not in text


def test_manifest_has_no_trust_claims_of_its_own(tmp_path: Path) -> None:
    """A manifest carries facts only; trust must come from signed metadata.

    The mechanism module must not emit fields that could be mistaken for an
    authorization or an installation promise.
    """

    root = tmp_path / "tree"
    _write(root, "a.txt", b"a")
    manifest = um.build_manifest(root, "1.0.0")
    for forbidden in ("installable", "runtime_authorized", "prototype", "signed", "signature"):
        assert forbidden not in manifest
    # A short build note is allowed but is not a trust signal.
    noted = um.build_manifest(root, "1.0.0", note="internal")
    assert noted["note"] == "internal"


def test_manifest_round_trip_through_disk(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    _write(root, "a.txt", b"a")
    manifest = um.build_manifest(root, "1.0.0")
    path = tmp_path / "manifest.json"
    digest = um.write_manifest(path, manifest)
    loaded = um.load_manifest(path)
    assert loaded == manifest
    assert digest == um.manifest_digest(manifest)


# --------------------------------------------------------------------------- #
# Diffing
# --------------------------------------------------------------------------- #
def test_diff_classifies_added_changed_removed_unchanged(built) -> None:
    plan = built["plan"]
    assert plan.changed == ("_internal/changed.pyd",)
    assert plan.added == ("_internal/added.txt",)
    assert plan.removed == ("_internal/removed.txt",)
    assert "_internal/unchanged.dll" in plan.unchanged
    assert plan.deliverables == ("_internal/added.txt", "_internal/changed.pyd")


def test_diff_counts_match_summary(built) -> None:
    summary = built["plan"].summary()
    assert summary["added"] == 1
    assert summary["changed"] == 1
    assert summary["removed"] == 1
    assert summary["deliverables"] == 2


def test_same_tree_produces_empty_plan(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    _write(root, "a.txt", b"a")
    manifest = um.build_manifest(root, "1.0.0")
    plan = um.diff_manifests(manifest, manifest)
    assert plan.deliverables == ()
    assert plan.removed == ()
    with pytest.raises(um.ManifestError):
        um.build_payload(root, plan, tmp_path / "empty.zip")


# --------------------------------------------------------------------------- #
# Payload packing
# --------------------------------------------------------------------------- #
def test_payload_contains_only_deliverables(built) -> None:
    with zipfile.ZipFile(built["archive"]) as archive:
        names = sorted(archive.namelist())
    assert names == sorted(built["plan"].deliverables)


def test_payload_bytes_match_target(built) -> None:
    expected = {
        entry["path"]: entry for entry in built["target_manifest"]["files"]
    }
    with zipfile.ZipFile(built["archive"]) as archive:
        for name in archive.namelist():
            data = archive.read(name)
            assert hashlib.sha256(data).hexdigest() == expected[name]["sha256"]


def test_payload_is_smaller_than_full_tree(built) -> None:
    total_target = built["target_manifest"]["total_bytes"]
    assert built["packed"]["archive_bytes"] < total_target


# --------------------------------------------------------------------------- #
# Path safety inside the archive
# --------------------------------------------------------------------------- #
def _forge_zip(path: Path, entries: list[tuple[str, bytes]]) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries:
            archive.writestr(name, data)


@pytest.mark.parametrize(
    "hostile",
    [
        "../escape.txt",
        "..\\escape.txt",
        "/absolute.txt",
        "C:/drive.txt",
        "a/../../b.txt",
        "dir//double.txt",
        "trailing./dot.txt",
        "space /name.txt",
    ],
)
def test_read_payload_rejects_hostile_paths(built, tmp_path: Path, hostile: str) -> None:
    forged = tmp_path / "forged.zip"
    _forge_zip(forged, [(hostile, b"x")])
    expected = {entry["path"]: entry for entry in built["target_manifest"]["files"]}
    with pytest.raises(um.ManifestError):
        list(um.read_payload_entries(forged, expected))


@pytest.mark.parametrize("reserved", ["CON", "con.txt", "aux", "LPT1.log", "NUL.dat"])
def test_read_payload_rejects_reserved_device_names(built, tmp_path: Path, reserved: str) -> None:
    forged = tmp_path / "forged.zip"
    _forge_zip(forged, [(reserved, b"x")])
    expected = {entry["path"]: entry for entry in built["target_manifest"]["files"]}
    with pytest.raises(um.ManifestError):
        list(um.read_payload_entries(forged, expected))


def test_read_payload_rejects_alternative_data_stream(built, tmp_path: Path) -> None:
    forged = tmp_path / "forged.zip"
    _forge_zip(forged, [("file.txt:stream", b"x")])
    expected = {entry["path"]: entry for entry in built["target_manifest"]["files"]}
    with pytest.raises(um.ManifestError):
        list(um.read_payload_entries(forged, expected))


def test_read_payload_rejects_unplanned_entry(built, tmp_path: Path) -> None:
    forged = tmp_path / "forged.zip"
    _forge_zip(forged, [("_internal/added.txt", b"BRAND NEW"), ("sneaky.txt", b"x")])
    expected = {entry["path"]: entry for entry in built["target_manifest"]["files"]}
    with pytest.raises(um.ManifestError):
        list(um.read_payload_entries(forged, expected))


def test_read_payload_rejects_duplicate_entries(built, tmp_path: Path) -> None:
    forged = tmp_path / "forged.zip"
    with pytest.warns(UserWarning):
        _forge_zip(forged, [("_internal/added.txt", b"BRAND NEW")] * 2)
    expected = {entry["path"]: entry for entry in built["target_manifest"]["files"]}
    with pytest.raises(um.ManifestError):
        list(um.read_payload_entries(forged, expected))


def test_read_payload_rejects_directory_entry(built, tmp_path: Path) -> None:
    forged = tmp_path / "forged.zip"
    with zipfile.ZipFile(forged, "w") as archive:
        archive.writestr("_internal/", b"")
    expected = {entry["path"]: entry for entry in built["target_manifest"]["files"]}
    with pytest.raises(um.ManifestError):
        list(um.read_payload_entries(forged, expected))


def test_read_payload_rejects_hash_mismatch(built, tmp_path: Path) -> None:
    forged = tmp_path / "forged.zip"
    _forge_zip(forged, [("_internal/added.txt", b"TAMPERED")])
    expected = {entry["path"]: entry for entry in built["target_manifest"]["files"]}
    with pytest.raises(um.PayloadMismatch):
        list(um.read_payload_entries(forged, expected))


# --------------------------------------------------------------------------- #
# Base verification
# --------------------------------------------------------------------------- #
def test_verify_base_accepts_matching_tree(built) -> None:
    result = um.verify_base(built["base"], built["base_manifest"])
    assert result.ok, result.report()
    assert result.missing == []
    assert result.corrupted == []


def test_verify_base_reports_missing_file(built) -> None:
    (built["base"] / "_internal/changed.pyd").unlink()
    result = um.verify_base(built["base"], built["base_manifest"])
    assert not result.ok
    assert "_internal/changed.pyd" in result.missing


def test_verify_base_reports_corrupted_file(built) -> None:
    _write(built["base"], "_internal/changed.pyd", b"LOCALLY-EDITED")
    result = um.verify_base(built["base"], built["base_manifest"])
    assert not result.ok
    assert "_internal/changed.pyd" in result.corrupted


def test_verify_base_reads_hashes_not_just_sizes(built) -> None:
    # Same size, different bytes: only a hash check catches this.
    original = (built["base"] / "_internal/changed.pyd").read_bytes()
    _write(built["base"], "_internal/changed.pyd", b"Z" * len(original))
    result = um.verify_base(built["base"], built["base_manifest"])
    assert "_internal/changed.pyd" in result.corrupted


def test_verify_base_tolerates_installer_generated_extras(built) -> None:
    # Uninstall.exe is generated by NSIS and is not in any manifest.
    result = um.verify_base(built["base"], built["base_manifest"])
    assert result.ok
    assert "Uninstall.exe" in result.extra


def test_verify_base_strict_mode_rejects_extras(built) -> None:
    result = um.verify_base(built["base"], built["base_manifest"], allow_extra=False)
    assert not result.ok


def test_verify_base_flags_unknown_file_that_would_be_overwritten(built) -> None:
    # A user file occupying a path the payload wants to write must be reported.
    _write(built["base"], "_internal/added.txt", b"USER FILE")
    result = um.verify_base(
        built["base"],
        built["base_manifest"],
        target_paths=built["plan"].deliverables,
    )
    assert "_internal/added.txt" in result.extra
    assert "_internal/added.txt" in result.extra_conflicts


def test_verify_base_detects_case_collisions(tmp_path: Path) -> None:
    """A tree that cannot be described by a manifest is refused, not silently merged.

    NTFS is case-insensitive, so ``alpha.txt`` and ``ALPHA.txt`` cannot coexist;
    the check that matters is that a manifest claiming both is rejected.
    """

    key_a = um.path_collision_key("_internal/Alpha.dll")
    key_b = um.path_collision_key("_internal/alpha.dll")
    assert key_a == key_b

    path = tmp_path / "m.json"
    entries = [
        {"path": "_internal/Alpha.dll", "size": 1, "sha256": "0" * 64},
        {"path": "_internal/alpha.dll", "size": 1, "sha256": "1" * 64},
    ]
    path.write_text(json.dumps({"schema": 1, "files": entries}), encoding="utf-8")
    with pytest.raises(um.ManifestError):
        um.load_manifest(path)


# --------------------------------------------------------------------------- #
# Manifest validation
# --------------------------------------------------------------------------- #
def test_load_manifest_rejects_wrong_schema(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"schema": 99, "files": []}), encoding="utf-8")
    with pytest.raises(um.ManifestError):
        um.load_manifest(path)


def test_load_manifest_rejects_unsorted_entries(tmp_path: Path) -> None:
    entry = {"path": "b.txt", "size": 1, "sha256": "0" * 64}
    other = {"path": "a.txt", "size": 1, "sha256": "0" * 64}
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"schema": 1, "files": [entry, other]}), encoding="utf-8")
    with pytest.raises(um.ManifestError):
        um.load_manifest(path)


def test_load_manifest_rejects_bad_hash(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text(
        json.dumps({"schema": 1, "files": [{"path": "a.txt", "size": 1, "sha256": "zz"}]}),
        encoding="utf-8",
    )
    with pytest.raises(um.ManifestError):
        um.load_manifest(path)


def test_load_manifest_rejects_traversal_entry(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text(
        json.dumps(
            {"schema": 1, "files": [{"path": "../evil.txt", "size": 1, "sha256": "0" * 64}]}
        ),
        encoding="utf-8",
    )
    with pytest.raises(um.ManifestError):
        um.load_manifest(path)


# --------------------------------------------------------------------------- #
# Staged apply
# --------------------------------------------------------------------------- #
def test_stage_produces_complete_target_tree(built, tmp_path: Path) -> None:
    work = tmp_path / "work"
    result = um.stage_payload(
        built["base"],
        built["base_manifest"],
        built["target_manifest"],
        built["plan"],
        built["archive"],
        work,
    )
    assert result.complete
    assert result.complete_marker is not None and result.complete_marker.is_file()
    # The marker lives beside the staging directory, not inside it, so the
    # staged tree matches the target manifest exactly.
    assert result.complete_marker.parent == result.staging_root.parent
    assert not (result.staging_root / ".complete").exists()
    for entry in built["target_manifest"]["files"]:
        staged = result.staging_root / entry["path"]
        assert staged.is_file(), entry["path"]
        assert um.sha256_file(staged) == entry["sha256"]
    staged_manifest = um.build_manifest(result.staging_root, "0.9.8")
    assert um.manifest_digest(staged_manifest) == um.manifest_digest(built["target_manifest"])


def test_stage_never_modifies_the_base_tree(built, tmp_path: Path) -> None:
    before = um.base_tree_fingerprint(built["base"])
    um.stage_payload(
        built["base"],
        built["base_manifest"],
        built["target_manifest"],
        built["plan"],
        built["archive"],
        tmp_path / "work",
    )
    after = um.base_tree_fingerprint(built["base"])
    assert before == after


def test_stage_does_not_carry_removed_files_into_target(built, tmp_path: Path) -> None:
    result = um.stage_payload(
        built["base"],
        built["base_manifest"],
        built["target_manifest"],
        built["plan"],
        built["archive"],
        tmp_path / "work",
    )
    assert not (result.staging_root / "_internal/removed.txt").exists()


def test_stage_rejects_corrupted_base_before_writing(built, tmp_path: Path) -> None:
    _write(built["base"], "_internal/changed.pyd", b"CORRUPTED")
    work = tmp_path / "work"
    with pytest.raises(um.BaseMismatch):
        um.stage_payload(
            built["base"],
            built["base_manifest"],
            built["target_manifest"],
            built["plan"],
            built["archive"],
            work,
        )
    # Nothing was staged, and the base was left alone.
    assert not work.exists() or not any(work.iterdir())
    assert (built["base"] / "_internal/changed.pyd").read_bytes() == b"CORRUPTED"


def test_stage_rejects_missing_base_file(built, tmp_path: Path) -> None:
    (built["base"] / "_internal/unchanged.dll").unlink()
    with pytest.raises(um.BaseMismatch):
        um.stage_payload(
            built["base"],
            built["base_manifest"],
            built["target_manifest"],
            built["plan"],
            built["archive"],
            tmp_path / "work",
        )


def test_stage_cleans_up_on_payload_failure(built, tmp_path: Path) -> None:
    forged = tmp_path / "forged.zip"
    _forge_zip(forged, [("_internal/added.txt", b"WRONG BYTES")])
    work = tmp_path / "work"
    with pytest.raises(um.PayloadMismatch):
        um.stage_payload(
            built["base"],
            built["base_manifest"],
            built["target_manifest"],
            built["plan"],
            forged,
            work,
        )
    # No half-finished staging directory is left behind for a later step to trust.
    leftovers = [p for p in work.iterdir()] if work.exists() else []
    assert leftovers == []


def test_stage_is_interruption_safe_marker_is_written_last(built, tmp_path: Path) -> None:
    result = um.stage_payload(
        built["base"],
        built["base_manifest"],
        built["target_manifest"],
        built["plan"],
        built["archive"],
        tmp_path / "work",
    )
    marker = json.loads(result.complete_marker.read_bytes())
    assert marker["target_manifest_sha256"] == um.manifest_digest(built["target_manifest"])
    assert marker["schema"] == um.SCHEMA
    # The marker must be the last thing written, so its mtime is not older than
    # any staged payload file.
    marker_mtime = result.complete_marker.stat().st_mtime_ns
    for entry in built["target_manifest"]["files"]:
        assert (result.staging_root / entry["path"]).stat().st_mtime_ns <= marker_mtime


def test_payload_archive_is_deterministic(tmp_path: Path, built) -> None:
    first = tmp_path / "one.zip"
    second = tmp_path / "two.zip"
    um.build_payload(built["target"], built["plan"], first)
    um.build_payload(built["target"], built["plan"], second)
    assert first.read_bytes() == second.read_bytes()


def test_stage_copy_mode_also_works(built, tmp_path: Path) -> None:
    result = um.stage_payload(
        built["base"],
        built["base_manifest"],
        built["target_manifest"],
        built["plan"],
        built["archive"],
        tmp_path / "work",
        link_mode="copy",
    )
    assert result.complete
    assert result.delivered == 2


# --------------------------------------------------------------------------- #
# Reparse points
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unsupported")
def test_manifest_refuses_reparse_point_in_payload(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    _write(root, "real.txt", b"a")
    link = root / "link.txt"
    try:
        link.symlink_to(root / "real.txt")
    except OSError:
        pytest.skip("symlink creation not permitted on this host")
    with pytest.raises(um.ManifestError):
        um.build_manifest(root, "1.0.0")


def test_envelope_is_self_describing(built) -> None:
    """The envelope binds a base manifest to a target manifest; it is not a grant."""

    envelope = built["envelope"]
    assert envelope["kind"] == "clipper-update-payload"
    assert envelope["base_version"] == "0.9.7"
    assert envelope["target_version"] == "0.9.8"
    assert envelope["base_manifest_sha256"] == um.manifest_digest(
        built["base_manifest"]
    )
    assert envelope["target_manifest_sha256"] == um.manifest_digest(
        built["target_manifest"]
    )
    # No field may imply the artifact is authorized on its own.
    for forbidden in ("installable", "runtime_authorized", "prototype", "trusted"):
        assert forbidden not in envelope


def test_setup_interlock_capability_is_optional(built) -> None:
    """Absence keeps every legacy envelope valid; 1 is emitted only on request."""

    base = built["base_manifest"]
    target = built["target_manifest"]
    plan = built["plan"]
    without = um.payload_envelope(
        base,
        target,
        plan,
        base_version="0.9.7",
        target_version="0.9.8",
        archive_bytes=1,
    )
    assert "setup_interlock_protocol" not in without

    with_capability = um.payload_envelope(
        base,
        target,
        plan,
        base_version="0.9.7",
        target_version="0.9.8",
        archive_bytes=1,
        setup_interlock_protocol=um.SETUP_INTERLOCK_PROTOCOL,
    )
    assert with_capability["setup_interlock_protocol"] == 1
    # Canonical bytes are deterministic and include the field only when set.
    assert b"setup_interlock_protocol" not in um.canonical_manifest_bytes(without)
    assert b'"setup_interlock_protocol":1' in um.canonical_manifest_bytes(
        with_capability
    )


@pytest.mark.parametrize("value", [True, False, "1", 0, 2, 1.0, [], {}])
def test_setup_interlock_capability_rejects_malformed_values(value) -> None:
    """A capability is a protocol number, never a truthy/string/version guess."""

    with pytest.raises(um.ManifestError, match="setup_interlock_protocol"):
        um.validate_setup_interlock_protocol(value)


def test_setup_interlock_capability_accepts_absence_and_the_known_protocol() -> None:
    assert um.validate_setup_interlock_protocol(None) is None
    assert um.validate_setup_interlock_protocol(1) == 1
