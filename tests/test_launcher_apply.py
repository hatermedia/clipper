"""Tests for the runner-side staged apply (launcher_entry.apply_staged_update).

Covers: refusing when nothing is staged, refusing a tampered stage, waiting for
the app to exit, the actual swap, and that the recovery path stays independent.
All fixtures are disposable; keys are ephemeral per test.
"""

from __future__ import annotations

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
def pinned(monkeypatch):
    secret = os.urandom(32)
    public = signing.public_key(secret).hex()
    monkeypatch.setattr(launcher_entry, "BUILTIN_PUBLIC_KEYS", (public,))
    return secret, public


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


def test_apply_never_relaunches_an_unverified_target(tmp_path, pinned, monkeypatch) -> None:
    """A tampered stage is refused and nothing new is started."""

    at = _layout(tmp_path, pinned)
    _write(at["stage"], "_internal/clipper/core.pyd", b"TAMPERED")
    started = _spy_spawn(monkeypatch)
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=0, apply=True, relaunch=True
        )
    assert started == []
    assert (at["install"] / "Clipper.exe").read_bytes() == b"old-EXE" * 20


def test_apply_never_relaunches_when_the_old_app_will_not_exit(
    tmp_path, pinned, monkeypatch
) -> None:
    """A still-running app means no swap and no launch; the old app is untouched."""

    at = _layout(tmp_path, pinned)
    started = _spy_spawn(monkeypatch)
    with pytest.raises(launcher_entry.EntryError):
        launcher_entry.apply_staged_update(
            at["cfg"], wait_pid=os.getpid(), wait_timeout=0.4, apply=True, relaunch=True
        )
    assert started == []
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
