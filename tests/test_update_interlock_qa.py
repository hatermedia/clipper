"""QA-only malformed-marker and Windows byte-lock interoperability checks.

These exercise the real `update_activate` interface against disposable state
roots. They do not install, activate, launch the app or use an installer.

The cross-process test is the important interoperability check: the parent holds
the production byte lock, a fresh Python process tries the same lock, and a
second attempt after release must succeed. That is the boundary the automatic
Setup helper, launcher and updater share.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import clipper
from clipper import update_activate

requires_windows = pytest.mark.skipif(
    os.name != "nt", reason="the production lock is a Windows byte lock"
)


def _marker(state: Path) -> Path:
    return update_activate.setup_interlock_path(state)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{not json",
        b"[]",
        b'{"schema": 1}',
        b'{"schema": 999, "pid": "not-an-int"}',
        b"\x00\xff\x00",
        b"not-json-at-all",
    ],
)
def test_malformed_marker_is_presence_only(tmp_path: Path, content: bytes) -> None:
    state = tmp_path / "state"
    marker = _marker(state)
    marker.parent.mkdir(parents=True)
    marker.write_bytes(content)

    assert update_activate.setup_interlock_present(state) is True
    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(state):
            raise AssertionError("a malformed marker must still block before mutation")

    # The failed attempt released the byte lock; removing the marker must make
    # the next owner admissible again.
    marker.unlink()
    with update_activate.transaction_lock(state):
        pass


def test_directory_at_marker_path_is_still_presence(tmp_path: Path) -> None:
    state = tmp_path / "state"
    marker = _marker(state)
    marker.mkdir(parents=True)
    assert update_activate.setup_interlock_present(state) is True
    with pytest.raises(update_activate.SetupInterlockBlocked):
        with update_activate.transaction_lock(state):
            raise AssertionError("a directory at the marker path must block")


@requires_windows
def test_transaction_lock_is_cross_process(tmp_path: Path) -> None:
    state = tmp_path / "state"
    package_src = Path(clipper.__file__).resolve().parents[1]
    environment = os.environ.copy()
    existing = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = (
        str(package_src) if not existing else str(package_src) + os.pathsep + existing
    )

    child = (
        "import sys\n"
        "from pathlib import Path\n"
        "from clipper.update_activate import transaction_lock, TransactionBusy\n"
        "try:\n"
        "    with transaction_lock(Path(sys.argv[1])):\n"
        "        print('acquired')\n"
        "        raise SystemExit(0)\n"
        "except TransactionBusy:\n"
        "    print('blocked')\n"
        "    raise SystemExit(17)\n"
    )

    def run_child() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", child, str(state)],
            capture_output=True,
            text=True,
            timeout=30,
            env=environment,
        )

    with update_activate.transaction_lock(state):
        blocked = run_child()
        assert blocked.returncode == 17, (blocked.stdout, blocked.stderr)

    acquired = run_child()
    assert acquired.returncode == 0, (acquired.stdout, acquired.stderr)
    assert "acquired" in acquired.stdout
