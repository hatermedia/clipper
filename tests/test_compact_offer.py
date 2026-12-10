"""Tests for the desktop-facing compact offer and its fallback behaviour.

Everything here is local and synthetic. No network, no install, no real key. The
desktop UI itself is exercised only through its pure decision helpers, so these
tests never construct a QApplication or touch the host install.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from clipper import compact_offer, signing, update, update_manifest


@pytest.fixture()
def keypair() -> tuple[bytes, str]:
    secret = os.urandom(32)
    return secret, signing.public_key(secret).hex()


def _release(**overrides) -> update.ReleaseInfo:
    base = dict(
        version="9.9.9",
        tag="v9.9.9",
        name="v9.9.9",
        notes="",
        page_url="https://github.com/hatermedia/clipper/releases/tag/v9.9.9",
        published_at="2026-12-09T00:00:00Z",
        installer_name="ClipperSetup-9.9.9.exe",
        installer_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperSetup-9.9.9.exe"
        ),
        installer_size=1024,
        checksums_name="SHA256SUMS-9.9.9.txt",
        checksums_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/SHA256SUMS-9.9.9.txt"
        ),
        payload_name="ClipperPayload-9.9.9.zip",
        payload_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperPayload-9.9.9.zip"
        ),
        payload_size=28_000_000,
        payload_envelope_name="ClipperPayload-9.9.9.json",
        payload_envelope_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperPayload-9.9.9.json"
        ),
        payload_base_version="9.9.8",
        payload_base_manifest_name="ClipperManifest-9.9.8.json",
        payload_base_manifest_url=(
            f"https://github.com/{update.GITHUB_REPO}/releases/download/"
            "v9.9.9/ClipperManifest-9.9.8.json"
        ),
    )
    base.update(overrides)
    return update.ReleaseInfo(**base)


# --------------------------------------------------------------------------- #
# Dark by default
# --------------------------------------------------------------------------- #
def test_offer_is_none_when_compact_is_dark(monkeypatch, keypair) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", False)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    assert compact_offer.build_offer(_release()) is None


def test_offer_is_none_without_a_trusted_key(monkeypatch) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", ())
    assert compact_offer.build_offer(_release()) is None


def test_offer_is_none_without_compact_assets(monkeypatch, keypair) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    release = _release(payload_name=None, payload_url=None)
    assert compact_offer.build_offer(release) is None


def test_offer_is_none_when_runner_is_not_provisioned(
    monkeypatch, keypair, tmp_path
) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", True)
    monkeypatch.setattr(update, "UPDATE_PUBLIC_KEYS", (keypair[1],))
    monkeypatch.setattr(update, "_local_install_root", lambda: tmp_path / "Programs" / "Clipper")
    monkeypatch.setattr(update, "_default_state_root", lambda: tmp_path / "ClipperData")
    assert compact_offer.runner_path(tmp_path / "ClipperData") is None
    assert compact_offer.build_offer(_release()) is None


def test_runner_path_finds_a_provisioned_runner(tmp_path) -> None:
    txn = tmp_path / "ClipperData"
    runner = tmp_path / "ClipperLauncher" / "ClipperLauncher.exe"
    runner.parent.mkdir(parents=True)
    runner.write_bytes(b"MZ")
    assert compact_offer.runner_path(txn) == runner


# --------------------------------------------------------------------------- #
# Offer description
# --------------------------------------------------------------------------- #
def test_offer_label_reports_exact_download_size() -> None:
    offer = compact_offer.CompactOffer(
        version="9.9.9", base_version="9.9.8",
        download_bytes=28_000_000, eligible=True, reason="eligible",
    )
    text = offer.label()
    assert "9.9.9" in text
    assert "26.7 MB" in text  # 28,000,000 / 1024 / 1024


def test_ineligible_offer_label_does_not_claim_a_size() -> None:
    offer = compact_offer.CompactOffer(
        version="9.9.9", base_version="9.9.8",
        download_bytes=0, eligible=False, reason="base_version_mismatch",
    )
    assert "MB" not in offer.label()


def test_describe_blockers_reports_dark(monkeypatch) -> None:
    monkeypatch.setattr(update, "COMPACT_UPDATES", False)
    blockers = compact_offer.describe_blockers(_release())
    assert blockers["available"] is False
    assert blockers["reason"] == "dark"


def test_describe_blockers_handles_no_release() -> None:
    assert compact_offer.describe_blockers(None)["reason"] == "no_release"


# --------------------------------------------------------------------------- #
# Guarded entry points
# --------------------------------------------------------------------------- #
def test_download_refuses_when_dark() -> None:
    with pytest.raises(compact_offer.CompactOfferError):
        compact_offer.download_offer(_release())


def test_handoff_refuses_without_a_runner(tmp_path) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    with pytest.raises(compact_offer.CompactOfferError):
        compact_offer.hand_off_to_runner(install, wait_pid=1)


def test_handoff_returns_runner_and_config(tmp_path) -> None:
    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    txn = tmp_path / "ClipperData"
    txn.mkdir()
    (txn / "staged").mkdir()
    (txn / "ClipperPayload-9.9.9.json").write_text("{}", encoding="utf-8")
    (txn / "ClipperManifest-9.9.8.json").write_text("{}", encoding="utf-8")
    runner = tmp_path / "Programs" / "ClipperLauncher" / "ClipperLauncher.exe"
    runner.parent.mkdir(parents=True)
    runner.write_bytes(b"MZ")
    (runner.parent / "launcher.json").write_text(
        json.dumps({
            "schema": 1,
            "install_dir": str(install),
            "transaction_root": str(txn),
            "exe_name": "Clipper.exe",
            "recovery_enabled": True,
        }),
        encoding="utf-8",
    )
    handoff = compact_offer.hand_off_to_runner(install, wait_pid=4242)
    assert handoff["runner"] == str(runner)
    assert handoff["wait_pid"] == 4242
    assert handoff["install_root"] == str(install)
    assert handoff["transaction_root"] == str(txn)


# --------------------------------------------------------------------------- #
# Module hygiene
# --------------------------------------------------------------------------- #
def test_compact_offer_never_touches_the_install_directory() -> None:
    """Staging may clean its own transaction dir, but the install dir is out of bounds.

    compact_offer is allowed to remove a previous ``staged`` directory, but it
    must never replace, rename, or delete anything under the install tree.
    """

    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "compact_offer.py").read_text(encoding="utf-8")
    # The only removal is of the staging directory it owns.
    assert "shutil.rmtree(staging" in source
    # Fallback consent records are atomically replaced *inside the updater-owned
    # transaction root*; nothing renames or deletes the install tree itself.
    assert "os.rename" not in source
    assert "install_dir.unlink" not in source
    assert "install_dir.replace" not in source
    assert "shutil.rmtree(install" not in source
    # It never calls activate(); applying belongs to the runner.
    assert "activate(" not in source


def test_compact_offer_does_not_read_environment() -> None:
    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "compact_offer.py").read_text(encoding="utf-8")
    assert "os.environ" not in source
    assert "getenv" not in source


# --------------------------------------------------------------------------- #
# Automatic signed full-installer fallback: consent + authenticated outcome
# --------------------------------------------------------------------------- #
def _attempt(tmp_path: Path, **overrides) -> dict:
    values = dict(
        attempt_id=compact_offer.new_attempt_id(),
        version="9.9.9",
        base_version="9.9.8",
        tag="v9.9.9",
        envelope_digest="a" * 64,
        install_root=str(tmp_path / "Programs" / "Clipper"),
        transaction_root=str(tmp_path / "ClipperData"),
        now=1_000.0,
    )
    values.update(overrides)
    written = compact_offer.record_fallback_attempt(**values)
    assert written is not None
    attempt = compact_offer.latest_fallback_attempt(tmp_path / "ClipperData")
    assert attempt is not None
    return attempt


def _correlation(attempt: dict, **overrides) -> dict:
    values = {
        "attempt_id": attempt["attempt_id"],
        "envelope_digest": attempt["envelope_digest"],
        "install_state": "unchanged",
        "version": attempt["version"],
        "base_version": attempt["base_version"],
        "status": "failed",
        "applied": False,
        "recorded_at": attempt["created_at"] + 60,
        "transaction_root": attempt["transaction_root"],
        "install_root": attempt["install_root"],
    }
    values.update(overrides)
    return values


def _decide(tmp_path: Path, attempt: dict, correlation: dict, **overrides):
    values = dict(
        now=attempt["created_at"] + 120,
        installed_version=attempt["base_version"],
        install_root=tmp_path / "Programs" / "Clipper",
    )
    values.update(overrides)
    return compact_offer.fallback_decision(attempt, correlation, **values)


def test_one_consent_record_is_read_write_once(tmp_path) -> None:
    attempt = _attempt(tmp_path)
    assert compact_offer.fallback_attempt_pending(attempt, tmp_path / "ClipperData")
    assert compact_offer.consume_fallback_attempt(attempt, tmp_path / "ClipperData")
    assert not compact_offer.consume_fallback_attempt(
        attempt, tmp_path / "ClipperData"
    )
    assert not compact_offer.fallback_attempt_pending(
        attempt, tmp_path / "ClipperData"
    )
    assert compact_offer.latest_fallback_attempt(tmp_path / "ClipperData") is None


def test_record_refuses_incomplete_or_unsafe_consent(tmp_path) -> None:
    assert (
        compact_offer.record_fallback_attempt(
            attempt_id="not-a-uuid",
            version="9.9.9",
            base_version="9.9.8",
            tag="v9.9.9",
            envelope_digest="a" * 64,
            install_root=tmp_path / "Clipper",
            transaction_root=tmp_path / "Data",
        )
        is None
    )
    assert (
        compact_offer.record_fallback_attempt(
            attempt_id=compact_offer.new_attempt_id(),
            version="9.9.9",
            base_version="9.9.8",
            tag="v9.9.9",
            envelope_digest="",
            install_root=tmp_path / "Clipper",
            transaction_root=tmp_path / "Data",
        )
        is None
    )


def test_known_safe_unchanged_and_rolled_back_allow_one_full_install(tmp_path) -> None:
    attempt = _attempt(tmp_path)
    for state in ("unchanged", "rolled_back"):
        decision = _decide(
            tmp_path, attempt, _correlation(attempt, install_state=state)
        )
        assert decision.automatic is True
        assert decision.reason == "known-safe"


def test_unresolved_or_unknown_install_state_never_permits_setup(tmp_path) -> None:
    attempt = _attempt(tmp_path)
    for state in ("unresolved", "", "maybe"):
        decision = _decide(
            tmp_path, attempt, _correlation(attempt, install_state=state)
        )
        assert decision.automatic is False
        assert decision.reason in {
            "install-not-known-safe",
            "no-authenticated-outcome",
        }


def test_consent_only_matches_the_exact_attempt_and_release(tmp_path) -> None:
    attempt = _attempt(tmp_path)
    assert (
        _decide(
            tmp_path,
            attempt,
            _correlation(attempt, envelope_digest="b" * 64),
        ).reason
        == "envelope-mismatch"
    )
    assert (
        _decide(
            tmp_path,
            attempt,
            _correlation(attempt, version="9.9.10"),
        ).reason
        == "version-mismatch"
    )
    assert (
        _decide(
            tmp_path,
            attempt,
            _correlation(attempt, attempt_id=compact_offer.new_attempt_id()),
        ).reason
        == "attempt-mismatch"
    )
    assert (
        _decide(
            tmp_path,
            attempt,
            _correlation(attempt, base_version="9.8.0"),
        ).reason
        == "base-version-mismatch"
    )


def test_installed_state_and_root_must_be_proved(tmp_path) -> None:
    attempt = _attempt(tmp_path)
    correlation = _correlation(attempt)
    assert (
        _decide(tmp_path, attempt, correlation, installed_version=None).reason
        == "no-installed-state"
    )
    assert (
        _decide(tmp_path, attempt, correlation, installed_version="9.9.0").reason
        == "installed-state-mismatch"
    )
    assert (
        _decide(
            tmp_path,
            attempt,
            correlation,
            install_root=tmp_path / "Elsewhere" / "Clipper",
        ).reason
        == "install-root-mismatch"
    )
    assert (
        _decide(
            tmp_path,
            attempt,
            correlation,
            installed_version="9.9.8",
        ).automatic
        is True
    )


def test_freshness_bounds_the_consent_and_the_outcome(tmp_path) -> None:
    attempt = _attempt(tmp_path)
    correlation = _correlation(attempt)
    assert (
        _decide(
            tmp_path,
            attempt,
            correlation,
            now=attempt["created_at"] + compact_offer.FALLBACK_CONSENT_MAX_AGE + 1,
        ).reason
        == "stale-consent"
    )
    assert (
        _decide(
            tmp_path,
            attempt,
            _correlation(
                attempt,
                recorded_at=attempt["created_at"]
                - compact_offer.FALLBACK_CLOCK_SKEW
                - 1,
            ),
        ).reason
        == "outcome-before-consent"
    )
    assert (
        _decide(
            tmp_path,
            attempt,
            _correlation(
                attempt,
                recorded_at=attempt["created_at"]
                + compact_offer.FALLBACK_OUTCOME_MAX_DELAY
                + 1,
            ),
            now=attempt["created_at"] + compact_offer.FALLBACK_OUTCOME_MAX_DELAY + 2,
        ).reason
        == "stale-outcome"
    )


def test_legacy_outcome_has_no_correlation_and_only_manual_fallback() -> None:
    legacy = {
        "schema": 1,
        "kind": "compact-apply-outcome",
        "version": "9.9.9",
        "base_version": "9.9.8",
        "status": "failed",
        "applied": False,
        "relaunched": False,
        "recorded_at": 123.0,
    }
    assert compact_offer.outcome_correlation(legacy) is None
    assert (
        compact_offer.fallback_decision(
            None,
            None,
            now=123.0,
            installed_version="9.9.8",
            install_root=Path("C:/Programs/Clipper"),
        ).reason
        == "no-consent"
    )


def test_failure_outcome_without_its_own_base_version_is_bound_by_digest(
    tmp_path,
) -> None:
    attempt = _attempt(tmp_path)
    # A refusal writes no plan, so the launcher may leave base_version empty.
    # The envelope digest still binds the exact signed base, and the locally
    # proved installed version supplies the base check.
    correlation = _correlation(attempt, base_version="")
    assert compact_offer.outcome_correlation(correlation) is not None
    assert _decide(tmp_path, attempt, correlation).automatic is True


def test_capabilities_probe_parses_only_an_explicit_document() -> None:
    assert compact_offer._parse_launcher_capabilities(
        b'{"schema": 1, "capabilities": ["attempt_id", "progress"]}'
    ) == frozenset({"attempt-id", "progress"})
    assert compact_offer._parse_launcher_capabilities(
        b'{"schema": 1, "attempt_id": true, "progress": true}'
    ) == frozenset({"attempt-id", "progress"})
    # An old launcher prints usage / exits non-zero: no capabilities, no flags.
    assert compact_offer._parse_launcher_capabilities(b"usage: ClipperLauncher") == frozenset()
    assert compact_offer._parse_launcher_capabilities(b'{"schema": 2, "capabilities": ["progress"]}') == frozenset()


def test_discard_removes_an_unspent_record(tmp_path) -> None:
    attempt = _attempt(tmp_path)
    compact_offer.discard_fallback_attempt(attempt["attempt_id"], tmp_path / "ClipperData")
    assert compact_offer.latest_fallback_attempt(tmp_path / "ClipperData") is None


def test_find_uses_the_exact_attempt_not_the_newest(tmp_path) -> None:
    first = _attempt(tmp_path)
    second = _attempt(tmp_path, now=2_000.0)
    root = tmp_path / "ClipperData"
    assert compact_offer.latest_fallback_attempt(root)["attempt_id"] == second["attempt_id"]
    found = compact_offer.find_fallback_attempt(first["attempt_id"], root)
    assert found is not None and found["attempt_id"] == first["attempt_id"]
    assert compact_offer.find_fallback_attempt("not-an-attempt", root) is None


# --------------------------------------------------------------------------- #
# Authenticated base parity (existing signed envelope + base manifest)
# --------------------------------------------------------------------------- #
def _parity_fixture(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from clipper import update_recovery

    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    txn = tmp_path / "ClipperData"
    txn.mkdir()
    target_manifest = {"version": "9.9.9", "files": []}
    target_digest = update_manifest.manifest_digest(target_manifest)
    envelope = txn / "ClipperPayload-9.9.9.json"
    envelope.write_text(
        json.dumps(
            {
                "target_version": "9.9.9",
                "target_manifest_sha256": target_digest,
                "setup_interlock_protocol": 1,
            }
        ),
        encoding="utf-8",
    )
    digest = hashlib.sha256(envelope.read_bytes()).hexdigest()
    sums = txn / "SHA256SUMS-9.9.9.txt"
    sums.write_text(
        "c" * 64 + "  ClipperSetup-9.9.9.exe\n", encoding="utf-8"
    )
    authority = SimpleNamespace(
        envelope_path=envelope,
        envelope={
            "target_version": "9.9.9",
            "target_manifest_sha256": target_digest,
            "setup_interlock_protocol": 1,
        },
        version="9.9.9",
        base_version="9.9.8",
        target_manifest=target_manifest,
        base_manifest={"version": "9.9.8", "files": []},
        checksums_path=sums,
    )
    attempt = {
        "schema": compact_offer.FALLBACK_SCHEMA,
        "kind": compact_offer.FALLBACK_KIND,
        "consent": compact_offer.FALLBACK_CONSENT,
        "attempt_id": "12345678-1234-4234-8234-123456789abc",
        "version": "9.9.9",
        "base_version": "9.9.8",
        "tag": "v9.9.9",
        "envelope_digest": digest,
        "install_root": str(install),
        "transaction_root": str(txn),
        "created_at": 1_000.0,
    }
    correlation = {
        "attempt_id": attempt["attempt_id"],
        "envelope_digest": digest,
        "install_state": "unchanged",
        "version": "9.9.9",
        "base_version": "9.9.8",
        "status": "failed",
        "applied": False,
        "recorded_at": 1_060.0,
        "transaction_root": str(txn),
        "install_root": str(install),
    }
    monkeypatch.setattr(
        update_recovery, "select_signed_authority", lambda *a, **k: authority
    )
    monkeypatch.setattr(
        update_recovery, "verify_backup_matches_manifest", lambda *a, **k: 7
    )
    monkeypatch.setattr(update, "installed_release_proof", lambda: (install, "9.9.8"))
    monkeypatch.setattr(update, "_local_version_file_ok", lambda root: "9.9.8")
    return attempt, correlation, authority


def test_parity_proof_requires_the_exact_signed_base_and_installer(tmp_path, monkeypatch) -> None:
    attempt, correlation, _authority = _parity_fixture(tmp_path, monkeypatch)

    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
    )

    assert reason == ""
    assert proof is not None
    assert proof.base_version == "9.9.8"
    assert proof.installer_sha256 == "c" * 64
    assert proof.verified_files == 7
    assert proof.lock_path.endswith("transaction.lock")
    assert proof.journal_path.endswith("activation.json")
    assert proof.claim_path.endswith("setup-claim.txt")
    assert proof.setup_interlock_protocol == update_manifest.SETUP_INTERLOCK_PROTOCOL
    assert proof.target_manifest_sha256 == update_manifest.manifest_digest(
        {"version": "9.9.9", "files": []}
    )
    assert proof.journal_sha256 == ""
    assert proof.as_interlock()["setup_interlock_protocol"] == "1"
    assert proof.as_interlock()["envelope_sha256"] == attempt["envelope_digest"]


def test_parity_proof_requires_the_exact_signed_interlock_declaration(
    tmp_path, monkeypatch
) -> None:
    attempt, correlation, authority = _parity_fixture(tmp_path, monkeypatch)

    for malformed in ("1", True, 2, 1.0):
        authority.envelope["setup_interlock_protocol"] = malformed
        proof, reason = compact_offer.prove_authenticated_base_parity(
            attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
        )
        assert proof is None
        assert reason == "setup-interlock-malformed"

    del authority.envelope["setup_interlock_protocol"]
    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
    )
    assert proof is None
    assert reason == "setup-interlock-unsupported"


def test_parity_proof_supports_an_ordinary_unicode_interlock_path(
    tmp_path, monkeypatch
) -> None:
    attempt, correlation, _authority = _parity_fixture(tmp_path, monkeypatch)
    unicode_install = tmp_path / "Programs" / "Cl\u00efpper"
    attempt["install_root"] = str(unicode_install)
    correlation["install_root"] = str(unicode_install)
    monkeypatch.setattr(
        update,
        "installed_release_proof",
        lambda: (unicode_install, "9.9.8"),
    )

    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
    )
    assert reason == ""
    assert proof is not None
    assert proof.install_root == str(unicode_install)
    assert proof.as_interlock()["install_root"] == str(unicode_install)


def test_parity_proof_refuses_a_claim_unsafe_interlock_path(
    tmp_path, monkeypatch
) -> None:
    attempt, correlation, _authority = _parity_fixture(tmp_path, monkeypatch)
    unsafe_install = tmp_path / "Programs" / "Clipper\r\nsuffix"
    attempt["install_root"] = str(unsafe_install)
    correlation["install_root"] = str(unsafe_install)
    monkeypatch.setattr(
        update,
        "installed_release_proof",
        lambda: (unsafe_install, "9.9.8"),
    )

    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
    )
    assert proof is None
    assert reason == "interlock-path-not-claim-safe"


def test_parity_proof_accepts_only_the_matching_terminal_rolled_back_journal(
    tmp_path, monkeypatch
) -> None:
    from dataclasses import replace

    from clipper import update_activate

    attempt, correlation, authority = _parity_fixture(tmp_path, monkeypatch)
    txn = Path(correlation["transaction_root"])
    journal = update_activate.ActivationJournal(
        root=txn,
        version="9.9.9",
        base_version="9.9.8",
        target_manifest_sha256=authority.envelope["target_manifest_sha256"],
        install_dir=Path(attempt["install_root"]),
        staging_dir=txn / "updates" / "9.9.9",
        backup_dir=txn / "backup-9.9.9",
        state=update_activate.STATE_SWAPPED,
        detail="simulated failure",
    )
    # Exercise the real rollback writer: a failure leaves a terminal
    # rolled_back journal on disk (nothing is moved because no backup exists).
    journal = update_activate._roll_back(journal, reason="simulated")
    assert journal.state == update_activate.STATE_ROLLED_BACK

    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
    )
    assert reason == ""
    assert proof is not None
    assert proof.journal_sha256 == update.sha256_file(
        update_activate.journal_path(txn)
    )

    for state in (
        update_activate.STATE_PREPARED,
        update_activate.STATE_SWAPPED,
        update_activate.STATE_VERIFIED,
    ):
        update_activate._write_journal(replace(journal, state=state))
        proof, reason = compact_offer.prove_authenticated_base_parity(
            attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
        )
        assert proof is None
        assert reason == "activation-journal-blocked"

    update_activate._write_journal(
        replace(journal, target_manifest_sha256="e" * 64)
    )
    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
    )
    assert proof is None
    assert reason == "activation-journal-blocked"

    update_activate._write_journal(
        replace(journal, staging_dir=tmp_path / "outside-staging")
    )
    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
    )
    assert proof is None
    assert reason == "activation-journal-blocked"


def test_parity_proof_fails_closed_on_base_or_state_mismatch(tmp_path, monkeypatch) -> None:
    from clipper import update_recovery

    attempt, correlation, _authority = _parity_fixture(tmp_path, monkeypatch)

    def mismatch(*args, **kwargs):
        raise RuntimeError("tree changed")

    monkeypatch.setattr(
        update_recovery, "verify_backup_matches_manifest", mismatch
    )
    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation
    )
    assert proof is None
    assert reason == "base-parity-mismatch"

    monkeypatch.setattr(
        update_recovery, "verify_backup_matches_manifest", lambda *a, **k: 7
    )
    monkeypatch.setattr(
        update, "installed_release_proof", lambda: (tmp_path / "Other", "9.9.8")
    )
    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation
    )
    assert proof is None
    assert reason == "installed-state-changed"


def test_parity_proof_requires_the_installer_in_authenticated_sums(tmp_path, monkeypatch) -> None:
    attempt, correlation, authority = _parity_fixture(tmp_path, monkeypatch)
    authority.checksums_path.write_text(
        "d" * 64 + "  ClipperPayload-9.9.9.zip\n", encoding="utf-8"
    )

    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation, installer_name="ClipperSetup-9.9.9.exe"
    )
    assert proof is None
    assert reason == "installer-not-in-signed-sums"


def test_parity_proof_refuses_another_envelope(tmp_path, monkeypatch) -> None:
    attempt, correlation, _authority = _parity_fixture(tmp_path, monkeypatch)
    correlation = dict(correlation, envelope_digest="f" * 64)

    proof, reason = compact_offer.prove_authenticated_base_parity(
        attempt, correlation
    )
    assert proof is None
    assert reason == "identity-mismatch"


def test_durable_setup_marker_blocks_offer_stage_and_settled(
    tmp_path, monkeypatch
) -> None:
    from clipper import update_activate

    install = tmp_path / "Programs" / "Clipper"
    install.mkdir(parents=True)
    txn = tmp_path / "ClipperData"
    txn.mkdir()
    update_activate.setup_interlock_path(txn).write_text("", encoding="utf-8")
    monkeypatch.setattr(update, "compact_updates_available", lambda: True)
    monkeypatch.setattr(update, "_local_install_root", lambda: install)
    monkeypatch.setattr(compact_offer, "_default_transaction_root", lambda: txn)

    assert (
        compact_offer.build_offer(
            _release(), install_root=install, transaction_root=txn
        )
        is None
    )
    assert compact_offer.transaction_settled(txn) == (False, "setup-interrupted")
    with pytest.raises(compact_offer.CompactOfferError, match="Setup was interrupted"):
        compact_offer.stage_for_runner(
            _release(), tmp_path / "archive.zip", txn, install_root=install
        )
    with pytest.raises(compact_offer.CompactOfferError, match="Setup was interrupted"):
        compact_offer._stage_for_runner(
            _release(), tmp_path / "archive.zip", txn, install_root=install
        )
    assert compact_offer.describe_blockers(_release())["reason"] == "setup_interrupted"
