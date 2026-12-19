from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from clipper import update_activate  # noqa: E402


@pytest.fixture()
def simulated_activation(monkeypatch, _fail_closed_registry):
    """Exercise the swap on disposable trees even on a non-Windows CI runner.

    Keep the native filesystem, lock implementation and registry test adapter.
    Only the activation platform check is simulated, and only for tests that
    opt in. The real platform gate is tested independently.
    """
    if sys.platform != "win32":
        monkeypatch.setattr(update_activate, "activation_supported", lambda **_: True)


@pytest.fixture()
def registry_writes() -> list[tuple[str, str]]:
    """Writes captured by the fail-closed test adapter for this test."""

    return []


@pytest.fixture(autouse=True)
def _fail_closed_registry(monkeypatch, registry_writes):
    """Never let any test touch the real HKCU version metadata.

    Every activation entrypoint (activation module, launcher apply/route,
    compact stage/apply) resolves ``update_activate._write_registry_version`` at
    call time, so replacing it here covers all in-process test paths. Tests that
    want to inspect writes use the ``registry_writes`` list instead of the real
    registry.
    """

    def fake_write(install_dir, version) -> None:
        registry_writes.append((str(install_dir), str(version)))

    fake_write._clipper_test_adapter = True  # type: ignore[attr-defined]
    monkeypatch.setattr(
        update_activate, "_write_registry_version", fake_write
    )
    return fake_write
