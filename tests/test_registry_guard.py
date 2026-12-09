"""Regression guard: tests never write real HKCU version metadata.

The actual Windows writer lives in ``update_activate._write_registry_version``
and is reached by every successful activation (direct, launcher apply, compact
stage/apply). The autouse fixture in ``tests/conftest.py`` replaces it with a
recording adapter before any test runs. These tests pin that guard so a future
test cannot silently start touching the developer's registry.
"""

from __future__ import annotations

from pathlib import Path

from clipper import update_activate


def test_registry_writer_is_the_fail_closed_test_adapter(registry_writes) -> None:
    writer = update_activate._write_registry_version
    assert getattr(writer, "_clipper_test_adapter", False) is True

    writer(Path("C:/fake-clipper"), "9.9.9")
    assert registry_writes == [
        (str(Path("C:/fake-clipper")), "9.9.9")
    ]


def test_conftest_installs_an_autouse_registry_guard() -> None:
    conftest = (
        Path(__file__).resolve().parents[1] / "tests" / "conftest.py"
    ).read_text(encoding="utf-8")
    assert "@pytest.fixture(autouse=True)" in conftest
    assert "_write_registry_version" in conftest
    assert "registry_writes" in conftest
