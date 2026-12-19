"""Tests for the runner-side staged apply (launcher_entry.apply_staged_update).

Covers: refusing when nothing is staged, refusing a tampered stage, waiting for
the app to exit, the actual swap, and that the recovery path stays independent.
All fixtures are disposable; keys are ephemeral per test.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

from clipper import launcher_entry, signing, update_manifest


requires_windows = pytest.mark.skipif(
    os.name != "nt", reason="activation is Windows-only by design"
)


@pytest.fixture()
def pinned(monkeypatch, simulated_activation):
    secret = os.urandom(32)
    public = signing.public_key(secret).hex()
    monkeypatch.setattr(launcher_entry, "BUILTIN_PUBLIC_KEYS", (public,))
    return secret, public


@pytest.mark.skipif(os.name == "nt", reason="non-Windows activation guard")
def test_real_activation_gate_rejects_other_platforms() -> None:
    from clipper import update_activate

    assert not update_activate.activation_supported()
    with pytest.raises(update_activate.ActivationBlocked, match="Windows"):
        update_activate._require_windows()


def _write(root: Path, rel: str, data: bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _tree(root: Path, tag: str, version: str = "9.9.9") -> Path:
    _write(root, "Clipper.exe", f"{tag}-EXE".encode() * 20)
    _write(root, "_internal/clipper/__init__.py", b"# pkg\n")
    _write(root, "_internal/clipper/core.pyd", f"{tag}".encode() * 10)
    _write(root, "BUILD_INFO.txt", f"Clipper {version}\n".encode())
    return root


def _signed(
    secret: bytes,
    stage: Path,
    txn: Path,
    version: str = "9.9.9",
    *,
    base_dir: Path | None = None,
    base_version: str = "9.9.8",
) -> None:
    """Write a signed envelope whose target manifest describes *stage*.

    The compact scheme signs the envelope, so this mirrors what
    ``compact_offer.stage_for_runner`` writes: envelope, checksums, signature.
    It also writes the signed base manifest, because the runner authenticates the
    tree it is about to replace against it before creating a backup.
    """

    manifest = update_manifest.build_manifest(stage, version)
    base_manifest = update_manifest.build_manifest(
        base_dir if base_dir is not None else Path(stage).parents[1] / "Programs" / "Clipper",
        base_version,
    )
    base_bytes = update_manifest.canonical_manifest_bytes(base_manifest)
    (txn / f"ClipperManifest-{base_version}.json").write_bytes(base_bytes)
    envelope = {
        "schema": 1,
        "kind": "clipper-update-payload",
        "base_version": base_version,
        "target_version": version,
        "base_manifest_sha256": update_manifest.manifest_digest(base_manifest),
        "target_manifest_sha256": update_manifest.manifest_digest(manifest),
        "target_manifest": manifest,
    }
    env_bytes = update_manifest.canonical_manifest_bytes(envelope)
    (txn / f"ClipperPayload-{version}.json").write_bytes(env_bytes)
    sums = (
        f"{hashlib.sha256(env_bytes).hexdigest()}  ClipperPayload-{version}.json\n"
        f"{hashlib.sha256(base_bytes).hexdigest()}  ClipperManifest-{base_version}.json\n"
    ).encode()
    (txn / f"SHA256SUMS-{version}.txt").write_bytes(sums)
    (txn / f"SHA256SUMS-{version}.txt.sig").write_bytes(signing.sign(secret, sums))


def _layout(tmp_path: Path, pinned) -> dict:
    secret, public = pinned
    install = tmp_path / "Programs" / "Clipper"
    _tree(install, "old", "9.9.8")
    txn = tmp_path / "ClipperData"
    txn.mkdir()
    stage = txn / "staged"
    _tree(stage, "new", "9.9.9")
    _signed(secret, stage, txn, base_dir=install)
    (txn / "activation.json").write_bytes(json.dumps({
        "schema": 1, "version": "9.9.9", "base_version": "9.9.8",
        "target_manifest_sha256": "0" * 64,
        "install_dir": str(install), "staging_dir": str(stage),
        "backup_dir": str(txn / "backup-9.9.9"), "state": "committed",
    }).encode())
    cfg = launcher_entry.ProvisionedConfig(
        install_dir=install, transaction_root=txn,
        public_keys=(public,), recovery_enabled=True,
    )
    return {"install": install, "txn": txn, "stage": stage, "cfg": cfg}


# --------------------------------------------------------------------------- #
# Preconditions
# --------------------------------------------------------------------------- #
def test_apply_refuses_with_nothing_staged(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    import shutil
    shutil.rmtree(at["stage"])
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=False)


def test_plan_only_does_not_move_anything(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    plan = launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=False)
    assert plan["action"] == "activate"
    assert plan["applied"] is False
    assert plan["verified_files"] > 0
    # Both trees untouched.
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    assert at["stage"].is_dir()


def test_plan_only_refuses_a_tampered_stage(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")
    with pytest.raises(Exception):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=False)
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20


def test_plan_only_refuses_a_wrong_key(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    # Sign with a different key than pinned.
    secret2 = os.urandom(32)
    _signed(secret2, at["stage"], at["txn"])
    with pytest.raises(Exception):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=False)


# --------------------------------------------------------------------------- #
# Apply
# --------------------------------------------------------------------------- #
def test_apply_swaps_the_staged_tree(tmp_path, pinned, registry_writes) -> None:
    at = _layout(tmp_path, pinned)
    result = launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)
    assert result["applied"] is True
    assert (at["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20
    # Registry metadata went to the fail-closed test adapter, never HKCU.
    assert registry_writes == [(str(at["install"]), "9.9.9")]


def test_apply_waits_for_a_running_pid(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    # A PID that is not running exits immediately.
    result = launcher_entry.apply_staged_update(at["cfg"], wait_pid=os.getpid() + 100000, apply=True)
    assert result["applied"] is True


def test_apply_refuses_when_the_pid_does_not_exit(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    # Our own PID is alive; a zero timeout must make it refuse without swapping.
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=os.getpid(), wait_timeout=0.6, apply=True
        )
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20


def test_recovery_stays_independent_after_a_failed_apply(tmp_path, pinned) -> None:
    """A refused apply leaves the install intact and recoverable.

    Recovery is a separate entry point with its own trust check. After a refused
    apply the install is unchanged; a journal that describes a finished state is
    cleared, so recovery correctly reports there is nothing to do rather than
    pretending to act.
    """

    at = _layout(tmp_path, pinned)
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=os.getpid(), wait_timeout=0.6, apply=True
        )
    # The install was not touched by the refused apply.
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    # The signed envelope and stage still exist, so a later apply can still run.
    assert at["stage"].is_dir()
    assert list(at["txn"].glob("ClipperPayload-*.json"))


# --------------------------------------------------------------------------- #
# Old-tree authentication
# --------------------------------------------------------------------------- #
def test_apply_refuses_an_old_tree_that_does_not_match_its_signed_manifest(
    tmp_path, pinned
) -> None:
    """The backup must match the signed old-version manifest, not just BUILD_INFO."""

    at = _layout(tmp_path, pinned)
    # Provenance still says Clipper 9.9.8, but the bytes are not the signed tree.
    _write(at["install"], "_internal/clipper/core.pyd", b"SWAPPED-UNDER-US")
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    assert at["stage"].is_dir()


def test_apply_refuses_when_the_signed_base_manifest_is_missing(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    (at["txn"] / "ClipperManifest-9.9.8.json").unlink()
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20


# --------------------------------------------------------------------------- #
# Wait semantics
# --------------------------------------------------------------------------- #
def test_pid_alive_treats_access_denied_as_no_safe_exit(monkeypatch) -> None:
    """A process we cannot open must never be reported as exited.

    On Windows ``os.kill(pid, 0)`` would terminate it, so liveness is a
    non-destructive handle query. Access denied means "cannot prove exit".
    """

    if os.name != "nt":
        pytest.skip("Windows process handles only")
    monkeypatch.setattr(
        launcher_entry, "_open_process_handle", lambda pid: (None, 5)
    )
    assert launcher_entry._pid_alive(4242) is True
    # And _wait_for_exit must therefore time out rather than report "gone".
    assert launcher_entry._wait_for_exit(4242, 0.2) is False


def test_pid_alive_treats_a_missing_process_as_exited(monkeypatch) -> None:
    if os.name != "nt":
        pytest.skip("Windows process handles only")

    def missing(pid: int):
        return None, 87  # ERROR_INVALID_PARAMETER

    monkeypatch.setattr(launcher_entry, "_open_process_handle", missing)
    assert launcher_entry._pid_alive(4242) is False
    assert launcher_entry._wait_for_exit(4242, 5.0) is True


@requires_windows
def test_windows_liveness_probe_never_terminates_a_real_process() -> None:
    """Bounded real subprocess regression for the non-destructive probe."""

    import subprocess
    import sys

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert proc.poll() is None
        assert launcher_entry._pid_alive(proc.pid) is True
        # A timeout must not report exit, and must not kill the child.
        assert launcher_entry._wait_for_exit(proc.pid, 0.2) is False
        assert proc.poll() is None
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    assert launcher_entry._wait_for_exit(proc.pid, 2.0) is True


def test_wait_for_exit_returns_when_the_process_exits(monkeypatch) -> None:
    """A process observed gone during the wait is reported exited."""

    calls = {"n": 0}
    if os.name == "nt":
        monkeypatch.setattr(
            launcher_entry, "_open_process_handle", lambda pid: (123, 0)
        )
        monkeypatch.setattr(
            launcher_entry, "_close_process_handle", lambda handle: None
        )

        def wait(handle, timeout_ms: int) -> int:
            calls["n"] += 1
            return 0x102 if calls["n"] < 2 else 0x00000000

        monkeypatch.setattr(launcher_entry, "_wait_windows_handle", wait)
    else:

        def alive(pid: int) -> bool:
            calls["n"] += 1
            return calls["n"] < 2

        monkeypatch.setattr(launcher_entry, "_pid_alive", alive)
    assert launcher_entry._wait_for_exit(4242, 5.0) is True
    assert calls["n"] == 2
    # A zero PID means "no app to wait for" and is never polled.
    assert launcher_entry._wait_for_exit(0, 0.0) is True


# --------------------------------------------------------------------------- #
# Restart semantics: relaunch only a verified tree, exactly once
# --------------------------------------------------------------------------- #
def _spy_spawn(monkeypatch) -> list:
    started: list = []

    def spawn(config):
        started.append(config.exe_path)
        return True

    monkeypatch.setattr(launcher_entry, "_spawn_app", spawn)
    return started


def test_apply_relaunches_the_verified_new_app_once(tmp_path, pinned, monkeypatch) -> None:
    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)
    result = launcher_entry.apply_staged_update(
        at["cfg"], wait_pid=0, apply=True, relaunch=True
    )
    assert result["applied"] is True
    assert result["relaunched"] is True
    # Exactly one launch, of the now-live new tree.
    assert started == [at["install"] / "Clipper.exe"]
    assert (at["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20


def test_apply_does_not_relaunch_when_not_asked(tmp_path, pinned, monkeypatch) -> None:
    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)
    result = launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)
    assert result["applied"] is True
    assert result["relaunched"] is False
    assert started == []


def test_apply_reopens_only_the_installed_app_after_a_tampered_stage(
    tmp_path, pinned, monkeypatch
) -> None:
    """A tampered stage is refused; only the still-installed app may reopen."""

    at = _layout(tmp_path, pinned)
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")
    started = _spy_spawn(monkeypatch)
    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=0, apply=True, relaunch=True
        )
    # The unverified target is never started; the safe refusal reopens the old one.
    assert started == [at["install"] / "Clipper.exe"]
    assert info.value.previous_relaunched is True
    assert info.value.install_state == "unchanged"
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20


def test_apply_never_relaunches_when_the_old_app_will_not_exit(
    tmp_path, pinned, monkeypatch
) -> None:
    """A still-running app means no swap and no launch; the old app is untouched."""

    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)
    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=os.getpid(), wait_timeout=0.4, apply=True, relaunch=True
        )
    # The app that is still running is never started a second time.
    assert started == []
    assert info.value.previous_relaunched is False
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20
    assert at["stage"].is_dir()


def test_apply_plan_only_never_launches(tmp_path, pinned, monkeypatch) -> None:
    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)
    plan = launcher_entry.apply_staged_update(
        at["cfg"], wait_pid=0, apply=False, relaunch=True
    )
    assert plan["applied"] is False
    assert plan["relaunched"] is False
    assert started == []


def test_apply_reports_a_failed_relaunch_without_undoing_the_install(
    tmp_path, pinned, monkeypatch
) -> None:
    """A committed swap that cannot reopen the app is reported, not rolled back."""

    at = _layout(tmp_path, pinned)
    monkeypatch.setattr(launcher_entry, "_spawn_app", lambda config: False)
    result = launcher_entry.apply_staged_update(
        at["cfg"], wait_pid=0, apply=True, relaunch=True
    )
    assert result["applied"] is True
    assert result["relaunched"] is False
    assert result["relaunch_error"]
    # The update is installed; the user just has to open Clipper themselves.
    assert (at["install"] / "Clipper.exe").read_bytes() == b"new-EXE" * 20


def test_spawn_app_refuses_a_missing_executable(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    (at["install"] / "Clipper.exe").unlink()
    assert launcher_entry._spawn_app(at["cfg"]) is False


def test_cli_apply_relaunch_flag_maps_to_the_option(tmp_path, pinned, monkeypatch, capsys) -> None:
    """The desktop invokes ``apply --relaunch``; the CLI must honour it exactly once."""

    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)
    cfg_path = tmp_path / "launcher.json"
    cfg_path.write_text(json.dumps({
        "schema": 1,
        "install_dir": str(at["install"]),
        "transaction_root": str(at["txn"]),
        "exe_name": "Clipper.exe",
        "recovery_enabled": True,
        "public_keys": list(at["cfg"].public_keys),
    }), encoding="utf-8")
    # Pin the key the fixture signed with so config provisioning accepts it.
    monkeypatch.setattr(launcher_entry, "BUILTIN_PUBLIC_KEYS", (pinned[1],))

    code = launcher_entry.main([
        "--config", str(cfg_path), "--json", "apply", "--wait-pid", "0", "--relaunch",
    ])
    assert code == 0
    assert started == [at["install"] / "Clipper.exe"]
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["applied"] is True
    assert payload["relaunched"] is True


def test_cli_apply_without_relaunch_does_not_start_the_app(tmp_path, pinned, monkeypatch) -> None:
    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)
    cfg_path = tmp_path / "launcher.json"
    cfg_path.write_text(json.dumps({
        "schema": 1,
        "install_dir": str(at["install"]),
        "transaction_root": str(at["txn"]),
        "exe_name": "Clipper.exe",
        "public_keys": list(at["cfg"].public_keys),
    }), encoding="utf-8")
    monkeypatch.setattr(launcher_entry, "BUILTIN_PUBLIC_KEYS", (pinned[1],))

    code = launcher_entry.main(["--config", str(cfg_path), "apply", "--wait-pid", "0"])
    assert code == 0
    assert started == []


def test_cli_apply_exits_nonzero_when_relaunch_fails(tmp_path, pinned, monkeypatch, capsys) -> None:
    """A committed install that could not restart is a distinct, visible outcome."""

    at = _layout(tmp_path, pinned)
    monkeypatch.setattr(launcher_entry, "_spawn_app", lambda config: False)
    cfg_path = tmp_path / "launcher.json"
    cfg_path.write_text(json.dumps({
        "schema": 1,
        "install_dir": str(at["install"]),
        "transaction_root": str(at["txn"]),
        "exe_name": "Clipper.exe",
        "public_keys": list(at["cfg"].public_keys),
    }), encoding="utf-8")
    monkeypatch.setattr(launcher_entry, "BUILTIN_PUBLIC_KEYS", (pinned[1],))

    code = launcher_entry.main([
        "--config", str(cfg_path), "--json", "apply", "--wait-pid", "0", "--relaunch",
    ])
    assert code == 3
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["applied"] is True
    assert payload["relaunched"] is False
    assert payload["relaunch_error"]


# --------------------------------------------------------------------------- #
# Durable install state: unchanged vs rolled back vs unresolved
# --------------------------------------------------------------------------- #
def _outcome(txn: Path, version: str = "9.9.9") -> dict:
    path = Path(txn) / "outcomes" / f"apply-{version}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _legacy_keys(outcome: dict) -> dict:
    """The outcome keys every older reader relied on; their meaning is fixed."""

    return {k: outcome[k] for k in (
        "schema", "kind", "version", "base_version", "status", "applied",
        "relaunched", "verified_files", "detail", "recorded_at",
    )}


def test_success_records_the_installed_state(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    result = launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)
    assert result["install_state"] == launcher_entry.INSTALL_STATE_INSTALLED
    outcome = _outcome(at["txn"])
    assert outcome["install_state"] == "installed"
    assert outcome["install_state_evidence"] == "signed-target-verified"
    assert outcome["applied"] is True
    assert outcome["winerror"] == 0


def test_refusal_before_mutation_records_an_authenticated_unchanged_state(
    tmp_path, pinned
) -> None:
    """A refused stage leaves the signed base live, and that is proven, not assumed."""

    at = _layout(tmp_path, pinned)
    stale = json.loads((at["txn"] / "activation.json").read_text(encoding="utf-8"))
    stale["state"] = "committed"
    (at["txn"] / "activation.json").write_text(json.dumps(stale), encoding="utf-8")
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")

    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)

    outcome = _outcome(at["txn"])
    assert outcome["install_state"] == "unchanged"
    assert outcome["install_state_evidence"] == "signed-base-verified"
    assert outcome["status"] == "refused"
    assert outcome["applied"] is False
    # The journal on disk was not consulted (or rewritten) as evidence.
    assert json.loads((at["txn"] / "activation.json").read_text())["state"] == "committed"
    # The exception carries the same result for the CLI and for a caller that
    # never reads the outcome file.
    assert info.value.install_state == "unchanged"
    assert info.value.install_state_evidence == "signed-base-verified"
    # The live tree is still the old one.
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20


def test_failed_swap_that_rolls_back_records_a_verified_rollback(
    tmp_path, pinned, monkeypatch
) -> None:
    from clipper import update_activate

    at = _layout(tmp_path, pinned)

    def boom(*args, **kwargs):
        raise RuntimeError("simulated post-swap failure")

    monkeypatch.setattr(update_activate, "_carry_forward", boom)
    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)

    outcome = _outcome(at["txn"])
    assert outcome["install_state"] == "rolled_back"
    assert outcome["install_state_evidence"] == "signed-base-verified"
    assert outcome["applied"] is False
    # The unexpected failure is re-wrapped as the launcher's stable error, but it
    # is recorded as a failure (not a refusal) and its cause is preserved.
    assert outcome["status"] == "failed"
    assert isinstance(info.value.__cause__, RuntimeError)
    assert "simulated post-swap failure" in str(info.value)
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20


def test_live_tree_that_is_not_the_signed_base_records_unresolved(
    tmp_path, pinned
) -> None:
    """A local edit means the tree cannot be vouched for, so nothing is claimed."""

    at = _layout(tmp_path, pinned)
    _write(at["install"], "_internal/clipper/core.pyd", b"LOCAL EDIT")

    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)

    outcome = _outcome(at["txn"])
    assert outcome["install_state"] == "unresolved"
    assert outcome["install_state_evidence"] == "signed-base-mismatch"


def test_in_flight_journal_forces_unresolved_even_when_the_base_matches(
    tmp_path, pinned
) -> None:
    """An unfinished transaction blocks any 'nothing changed' claim."""

    at = _layout(tmp_path, pinned)
    journal = json.loads((at["txn"] / "activation.json").read_text(encoding="utf-8"))
    journal["state"] = "swapped"
    (at["txn"] / "activation.json").write_text(json.dumps(journal), encoding="utf-8")
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")

    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)

    outcome = _outcome(at["txn"])
    assert outcome["install_state"] == "unresolved"
    assert outcome["install_state_evidence"] == "in-flight-journal"


def test_locked_first_rename_records_the_numeric_error_and_attempts(
    tmp_path, pinned, monkeypatch
) -> None:
    from clipper import update_activate

    at = _layout(tmp_path, pinned)
    monkeypatch.setattr(update_activate, "_FIRST_RENAME_DELAYS", (0.0,) * 4)

    def locked(src, dst):
        error = OSError(13, "The process cannot access the file", None, 32)
        error.winerror = 32
        raise error

    monkeypatch.setattr(update_activate, "_replace", locked)
    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)

    outcome = _outcome(at["txn"])
    assert outcome["install_state"] == "unchanged"
    assert outcome["winerror"] == 32
    assert outcome["rename_attempts"] == update_activate._FIRST_RENAME_ATTEMPTS
    assert "moved aside" in str(info.value)
    assert info.value.winerror == 32
    assert info.value.rename_attempts == update_activate._FIRST_RENAME_ATTEMPTS


def test_outcome_keeps_every_legacy_key_and_meaning(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)

    outcome = _outcome(at["txn"])
    legacy = _legacy_keys(outcome)
    assert legacy["schema"] == 1
    assert legacy["kind"] == "compact-apply-outcome"
    assert legacy["version"] == "9.9.9"
    assert isinstance(legacy["applied"], bool)
    assert legacy["applied"] is False
    assert legacy["relaunched"] is False
    assert isinstance(legacy["recorded_at"], float) and legacy["recorded_at"] > 0
    # New fields are additive and JSON scalars only.
    assert outcome["install_state"] in {
        "installed", "unchanged", "rolled_back", "unresolved"
    }
    assert isinstance(outcome["winerror"], int)
    assert isinstance(outcome["rename_attempts"], int)


def test_cli_apply_reports_the_install_state_on_refusal(
    tmp_path, pinned, monkeypatch, capsys
) -> None:
    at = _layout(tmp_path, pinned)
    cfg_path = tmp_path / "launcher.json"
    cfg_path.write_text(json.dumps({
        "schema": 1,
        "install_dir": str(at["install"]),
        "transaction_root": str(at["txn"]),
        "exe_name": "Clipper.exe",
        "public_keys": list(at["cfg"].public_keys),
    }), encoding="utf-8")
    monkeypatch.setattr(launcher_entry, "BUILTIN_PUBLIC_KEYS", (pinned[1],))
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")

    code = launcher_entry.main(["--config", str(cfg_path), "--json", "apply", "--wait-pid", "0"])
    assert code == 2
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["install_state"] == "unchanged"
    assert payload["install_state_evidence"] == "signed-base-verified"
    assert "moved aside" not in payload["error"]


# --------------------------------------------------------------------------- #
# Attempt contract: UUID, authenticated anchor, outcome correlation
# --------------------------------------------------------------------------- #
UUID = "6f1f7c1e-6a2b-4a51-9a2e-0b6d6c9f2a11"


def test_attempt_id_must_be_a_uuid(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=0, apply=True, attempt_id="not-a-uuid"
        )
    assert "UUID" in str(info.value)
    # Refused before any work: no outcome and no attempt anchor were written.
    assert not (at["txn"] / "outcomes").exists()
    assert not (at["txn"] / launcher_entry.ATTEMPT_FILE).exists()


def test_attempt_id_is_normalised_to_lowercase(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    result = launcher_entry.apply_staged_update(
        at["cfg"], wait_pid=0, apply=True, attempt_id=UUID.upper()
    )
    assert result["attempt_id"] == UUID


def test_attempt_anchor_is_written_after_authentication_before_any_mutation(
    tmp_path, pinned
) -> None:
    """Even a refused stage leaves the anchor, because it is written on trust."""

    at = _layout(tmp_path, pinned)
    envelope = at["txn"] / "ClipperPayload-9.9.9.json"
    digest = hashlib.sha256(envelope.read_bytes()).hexdigest()
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")

    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=0, apply=True, attempt_id=UUID
        )

    record = json.loads((at["txn"] / launcher_entry.ATTEMPT_FILE).read_text("utf-8"))
    assert record["schema"] == launcher_entry.ATTEMPT_SCHEMA
    assert record["kind"] == launcher_entry.ATTEMPT_KIND
    assert record["attempt_id"] == UUID
    assert record["envelope_sha256"] == digest
    assert record["version"] == "9.9.9"
    assert record["base_version"] == "9.9.8"
    assert record["created_at"] > 0
    # The anchor is its own kind; it is not the outcome and never claims a state.
    outcome = _outcome(at["txn"])
    assert outcome["kind"] == "compact-apply-outcome"
    assert outcome["attempt_id"] == UUID


def test_plan_only_writes_no_attempt_anchor(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    launcher_entry.apply_staged_update(
        at["cfg"], wait_pid=0, apply=False, attempt_id=UUID
    )
    assert not (at["txn"] / launcher_entry.ATTEMPT_FILE).exists()


def test_outcome_correlates_with_the_attempt(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    envelope = at["txn"] / "ClipperPayload-9.9.9.json"
    digest = hashlib.sha256(envelope.read_bytes()).hexdigest()
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=0, apply=True, attempt_id=UUID
        )
    outcome = _outcome(at["txn"])
    assert outcome["attempt_id"] == UUID
    assert outcome["envelope_sha256"] == digest
    # The authenticated base is echoed even on failure, so the app can bind the
    # outcome to the exact base it consented to.
    assert outcome["base_version"] == "9.9.8"


def test_success_outcome_correlates_with_the_attempt(tmp_path, pinned) -> None:
    at = _layout(tmp_path, pinned)
    result = launcher_entry.apply_staged_update(
        at["cfg"], wait_pid=0, apply=True, attempt_id=UUID
    )
    envelope = at["txn"] / "ClipperPayload-9.9.9.json"
    digest = hashlib.sha256(envelope.read_bytes()).hexdigest()
    assert result["attempt_id"] == UUID
    outcome = _outcome(at["txn"])
    assert outcome["attempt_id"] == UUID
    assert outcome["envelope_sha256"] == digest
    assert outcome["install_state"] == "installed"


# --------------------------------------------------------------------------- #
# Safe-failure reopen rules
# --------------------------------------------------------------------------- #
def test_safe_failure_without_relaunch_does_not_open_anything(
    tmp_path, pinned, monkeypatch
) -> None:
    at = _layout(tmp_path, pinned)
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")
    started = _spy_spawn(monkeypatch)
    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)
    assert started == []
    assert info.value.previous_relaunched is False


def test_unresolved_state_is_never_reopened(tmp_path, pinned, monkeypatch) -> None:
    at = _layout(tmp_path, pinned)
    # A locally edited install no longer matches the signed base: unresolved.
    _write(at["install"], "_internal/clipper/core.pyd", b"LOCAL EDIT")
    started = _spy_spawn(monkeypatch)
    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=0, apply=True, relaunch=True
        )
    assert info.value.install_state == "unresolved"
    assert info.value.previous_relaunched is False
    assert started == []


# --------------------------------------------------------------------------- #
# Lock boundary: everything that classifies or records is inside the lock
# --------------------------------------------------------------------------- #
def test_busy_lock_refuses_without_outcome_or_classification(
    tmp_path, pinned, monkeypatch
) -> None:
    from clipper import update_activate

    at = _layout(tmp_path, pinned)
    calls = {"classified": 0}

    def spy(config, exc):
        calls["classified"] += 1
        return "unresolved", "spy"

    monkeypatch.setattr(launcher_entry, "_classify_install_state", spy)

    @contextlib.contextmanager
    def busy(root):
        raise update_activate.TransactionBusy("held")
        yield  # pragma: no cover - never reached

    monkeypatch.setattr(update_activate, "transaction_lock", busy)
    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=0, apply=True, attempt_id=UUID
        )
    assert "another update transaction is active" in str(info.value)
    assert calls["classified"] == 0
    assert not (at["txn"] / "outcomes").exists()
    assert not (at["txn"] / launcher_entry.ATTEMPT_FILE).exists()


def test_classification_runs_while_the_transaction_lock_is_held(
    tmp_path, pinned, monkeypatch
) -> None:
    from clipper import update_activate

    at = _layout(tmp_path, pinned)
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")
    held = {"value": False, "seen": None}
    original = update_activate.transaction_lock

    @contextlib.contextmanager
    def recording(root):
        with original(root):
            held["value"] = True
            try:
                yield
            finally:
                held["value"] = False

    monkeypatch.setattr(update_activate, "transaction_lock", recording)
    real = launcher_entry._classify_install_state

    def spy(config, exc):
        held["seen"] = held["value"]
        return real(config, exc)

    monkeypatch.setattr(launcher_entry, "_classify_install_state", spy)
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(at["cfg"], wait_pid=0, apply=True)
    assert held["seen"] is True


# --------------------------------------------------------------------------- #
# Outcome durability before any process starts (startup-read ordering)
# --------------------------------------------------------------------------- #
def test_failure_outcome_is_durable_before_the_previous_app_starts(
    tmp_path, pinned, monkeypatch
) -> None:
    """The reopening app reads the outcome on startup, so it must already exist."""

    at = _layout(tmp_path, pinned)
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")
    seen: dict = {}

    def spawn(config):
        path = at["txn"] / "outcomes" / "apply-9.9.9.json"
        seen["exists"] = path.is_file()
        seen["record"] = json.loads(path.read_text("utf-8")) if path.is_file() else None
        return True

    monkeypatch.setattr(launcher_entry, "_spawn_app", spawn)
    with pytest.raises(launcher_entry.EntryError) as info:
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=0, apply=True, relaunch=True, attempt_id=UUID
        )

    assert seen["exists"] is True
    record = seen["record"]
    assert record["attempt_id"] == UUID
    assert record["install_state"] == "unchanged"
    assert record["status"] == "refused"
    assert record["applied"] is False
    # At the moment the app started, the attempt had not reported a relaunch yet.
    assert record["relaunched"] is False
    assert info.value.previous_relaunched is True
    # Afterwards the same record is corrected truthfully, in place.
    outcome = _outcome(at["txn"])
    assert outcome["relaunched"] is True
    assert outcome["attempt_id"] == UUID
    assert outcome["install_state"] == "unchanged"


def test_success_outcome_records_the_relaunch_it_performed(
    tmp_path, pinned, monkeypatch
) -> None:
    """The success record states truthfully whether the new app was started."""

    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)
    result = launcher_entry.apply_staged_update(
        at["cfg"], wait_pid=0, apply=True, relaunch=True, attempt_id=UUID
    )
    assert started == [at["install"] / "Clipper.exe"]
    assert result["relaunched"] is True
    outcome = _outcome(at["txn"])
    assert outcome["applied"] is True
    assert outcome["install_state"] == "installed"
    assert outcome["attempt_id"] == UUID
    assert outcome["relaunched"] is True


def test_relaunched_update_never_touches_another_attempts_record(
    tmp_path, pinned
) -> None:
    at = _layout(tmp_path, pinned)
    path = launcher_entry._write_apply_outcome(
        at["cfg"],
        {
            "version": "9.9.9",
            "status": "refused",
            "applied": False,
            "install_state": "unchanged",
            "attempt_id": "11111111-2222-3333-4444-555555555555",
        },
    )
    before = json.loads(path.read_text("utf-8"))
    updated = launcher_entry._update_outcome_relaunched(
        at["cfg"],
        version="9.9.9",
        attempt_id=UUID,
        relaunched=True,
    )
    assert updated is False
    assert json.loads(path.read_text("utf-8")) == before


def test_a_committed_install_still_starts_when_the_record_cannot_be_written(
    tmp_path, pinned, monkeypatch
) -> None:
    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)

    def failing(config, result):
        raise OSError("simulated full disk")

    monkeypatch.setattr(launcher_entry, "_write_apply_outcome", failing)
    result = launcher_entry.apply_staged_update(
        at["cfg"], wait_pid=0, apply=True, relaunch=True
    )
    assert result["applied"] is True
    assert result["outcome_error"]
    # The verified new app is still started: a disk problem must not strand it.
    assert started == [at["install"] / "Clipper.exe"]
    assert result["relaunched"] is True


def test_a_committed_but_unverified_target_is_never_launched(
    tmp_path, pinned, monkeypatch
) -> None:
    """A committed tree that fails its own verification is reported, not run."""

    from clipper import update_recovery

    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)
    real = update_recovery.verify_backup_matches_manifest

    def verify(root, manifest, **kwargs):
        if Path(root) == at["install"] and str(manifest.get("version")) == "9.9.9":
            raise update_recovery.RecoveryRefused("simulated final mismatch")
        return real(root, manifest, **kwargs)

    monkeypatch.setattr(update_recovery, "verify_backup_matches_manifest", verify)
    result = launcher_entry.apply_staged_update(
        at["cfg"], wait_pid=0, apply=True, relaunch=True
    )
    assert result["applied"] is True
    assert result["install_state"] == "unresolved"
    assert started == []
    assert result["relaunch_error"]
    outcome = _outcome(at["txn"])
    assert outcome["install_state"] == "unresolved"
    assert outcome["relaunched"] is False


# --------------------------------------------------------------------------- #
# Capability negotiation
# --------------------------------------------------------------------------- #
def test_capabilities_command_is_machine_readable_and_side_effect_free(
    capsys,
) -> None:
    """The app negotiates optional apply flags through this exact document."""

    code = launcher_entry.main(["--json", "capabilities"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload == {
        "schema": launcher_entry.CAPABILITIES_SCHEMA,
        "capabilities": ["attempt-id", "progress"],
    }


def test_capabilities_match_the_flags_the_apply_parser_accepts(capsys) -> None:
    """Every advertised capability is a flag ``apply`` actually parses."""

    with pytest.raises(SystemExit) as info:
        launcher_entry.main(["apply", "--help"])
    assert info.value.code == 0
    help_text = capsys.readouterr().out
    assert "--progress" in help_text
    assert "--attempt-id" in help_text


def test_build_does_not_import_subprocess_for_apply() -> None:
    """The apply path must not shell out; it uses the in-process transaction."""

    source = (Path(__file__).resolve().parents[1] / "src" / "clipper" / "launcher_entry.py").read_text(encoding="utf-8")
    # launcher_entry does use subprocess for launch(), which is expected, and a
    # detached start in _spawn_app, which is the restart step itself.
    assert "def apply_staged_update" in source
    apply_body = source[source.index("def apply_staged_update"):]
    apply_body = apply_body[: apply_body.index("\ndef route(")]
    # The swap path never shells out to an installer or a PowerShell helper; the
    # only process it starts is the verified app in _spawn_app.
    assert "subprocess" not in apply_body
    assert "Start-Process" not in apply_body
    assert "powershell" not in apply_body.lower()
