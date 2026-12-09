"""Desktop-only tests for the compact update path.

Everything here is synthetic and offscreen: no network, no installer, no real
install tree, no host app. The workers run their own ``run()`` synchronously so
the test observes exactly what the GUI would receive over the queued signals.
"""

from __future__ import annotations

import inspect
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

PySide6 = pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from clipper import compact_offer  # noqa: E402
import clipper.desktop as desktop  # noqa: E402
from clipper.desktop import (  # noqa: E402
    CompactDownloadWorker,
    MainWindow,
    UpdateCheckWorker,
)
from clipper.update import ReleaseInfo  # noqa: E402


def _release(version: str = "9.9.9") -> ReleaseInfo:
    return ReleaseInfo(
        version=version,
        tag=f"v{version}",
        name=f"Clipper {version}",
        notes="",
        page_url="https://github.com/hatermedia/clipper/releases",
        published_at="",
        installer_name=f"ClipperSetup-{version}.exe",
        installer_url=f"https://github.com/hatermedia/clipper/releases/{version}.exe",
    )


def _offer(*, version: str = "9.9.9", size: int = 28_000_000) -> compact_offer.CompactOffer:
    return compact_offer.CompactOffer(
        version=version,
        base_version="9.9.8",
        download_bytes=size,
        eligible=True,
        reason="eligible",
    )


def _window(monkeypatch, *, release=None, generation: int = 0):
    calls: list[tuple] = []
    state: dict = {"label": "", "action": "", "tooltip": ""}

    fake = SimpleNamespace(
        _diagnostic=False,
        _update_shutdown=False,
        _closing=False,
        _update_generation=generation,
        _update_pending_token=0,
        _manual_update_check=True,
        _update_intent="",
        _view_release_only=False,
        _update_reason="",
        update_digest="",
        update_release=release,
        update_installer=None,
        compact_offer=None,
        _compact_archive=None,
        _compact_summary={},
        _compact_staged={},
        queue_worker=None,
        pending_verify_worker=None,
        update_check_worker=None,
        update_download_worker=None,
        status=SimpleNamespace(setText=lambda value: calls.append(("status", value))),
        update_label=SimpleNamespace(
            setText=lambda value: state.__setitem__("label", value)
        ),
        update_action=SimpleNamespace(
            setText=lambda value: state.__setitem__("action", value),
            setEnabled=lambda value: calls.append(("enabled", value)),
            setToolTip=lambda value: state.__setitem__("tooltip", value),
        ),
        update_bar=SimpleNamespace(
            show=lambda: calls.append(("show_bar", None)),
            hide=lambda: calls.append(("hide_bar", None)),
        ),
        _busy=lambda: False,
        close=lambda: calls.append(("close", None)),
    )
    for name in (
        "_update_found",
        "_update_generation_guard",
        "_update_is_stale",
        "_compact_ready",
        "_compact_failed",
        "_compact_status",
        "_download_ready",
        "_download_failed",
        "_download_progress",
        "_install_compact",
    ):
        setattr(fake, name, getattr(MainWindow, name).__get__(fake))
    return fake, calls, state


# --------------------------------------------------------------------------- #
# Eligibility runs on the check worker, never in the GUI slot
# --------------------------------------------------------------------------- #
def test_update_check_worker_builds_the_offer_before_emitting(monkeypatch) -> None:
    release = _release()
    offer = _offer()
    events: list[tuple] = []
    statuses: list[str] = []

    monkeypatch.setattr(
        desktop, "check_with_cache", lambda **kwargs: (release, False)
    )
    monkeypatch.setattr(
        desktop.compact_offer,
        "build_offer",
        lambda candidate: events.append(("offer", candidate)) or offer,
    )

    worker = UpdateCheckWorker()
    worker.status.connect(statuses.append)
    worker.found.connect(lambda found_release, found_offer: events.append(
        ("found", found_release, found_offer)
    ))
    worker.run()

    assert events == [("offer", release), ("found", release, offer)]
    assert any("update options" in text.lower() for text in statuses)


def test_update_found_uses_the_worker_offer_without_rebuilding_it(
    monkeypatch,
) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("the GUI slot must not build the compact offer")

    monkeypatch.setattr(desktop.compact_offer, "build_offer", forbidden)
    fake, calls, state = _window(monkeypatch)
    release = _release()
    offer = _offer()

    MainWindow._update_found(fake, release, offer, 0)

    assert fake.compact_offer is offer
    assert fake._update_intent == "compact_download"
    assert "smaller update, 26.7 MB" in state["label"]
    assert state["action"] == "Download update"


def test_ineligible_offer_keeps_the_full_installer_and_claims_no_size(
    monkeypatch,
) -> None:
    fake, calls, state = _window(monkeypatch)
    release = _release()
    offer = compact_offer.CompactOffer(
        version="9.9.9",
        base_version="9.9.8",
        download_bytes=0,
        eligible=False,
        reason="payload_size_unusable",
    )

    MainWindow._update_found(fake, release, offer, 0)

    assert fake._update_intent == "download"
    assert state["action"] == "Download update"
    assert "smaller update" not in state["label"]
    assert "MB" not in state["label"]


def test_compact_status_shows_staging_and_ignores_a_superseded_release(
    monkeypatch,
) -> None:
    fake, calls, state = _window(
        monkeypatch, release=_release("9.9.10"), generation=2
    )
    MainWindow._compact_status(fake, "Preparing the smaller update…", 2, "9.9.10")
    assert "Preparing" in state["label"]
    assert state["action"] == "Preparing…"

    state["label"] = ""
    state["action"] = ""
    MainWindow._compact_status(fake, "Preparing the smaller update…", 2, "9.9.9")
    assert state["label"] == ""
    assert state["action"] == ""


def test_a_late_compact_result_never_overrides_a_newer_release(
    monkeypatch,
) -> None:
    fake, calls, state = _window(
        monkeypatch, release=_release("9.9.9"), generation=5
    )
    fake._compact_staged = {"complete": True, "verified_files": 3, "version": "9.9.9"}
    fake._compact_archive = Path("C:/cache/old-payload.zip")
    fake._compact_summary = {"files": 3}
    fake._update_intent = "compact_install"
    fake.update_installer = Path("C:/cache/old-installer.exe")
    fake.update_download_worker = SimpleNamespace(isRunning=lambda: True)

    MainWindow._update_found(fake, _release("9.9.10"), _offer(version="9.9.10"), 5)

    assert fake.update_release.version == "9.9.10"
    assert fake._update_intent == "compact_download"
    assert fake._compact_staged == {}
    assert fake._compact_archive is None
    assert fake._compact_summary == {}
    assert fake.update_installer is None
    assert "9.9.10" in state["label"]

    # A worker that started for 9.9.9 finishes late: its ready and failure
    # signals must be dropped without touching the 9.9.10 offer.
    MainWindow._compact_ready(
        fake,
        "C:/tmp/old-payload.zip",
        {},
        {"complete": True, "verified_files": 3, "version": "9.9.9"},
        5,
        "9.9.9",
    )
    MainWindow._compact_failed(fake, "disk full", 5, "9.9.9")

    assert fake.update_release.version == "9.9.10"
    assert fake._update_intent == "compact_download"
    assert fake._compact_staged == {}
    assert fake.compact_offer is not None
    assert fake.compact_offer.version == "9.9.10"
    assert "9.9.10" in state["label"]


def test_a_late_full_download_is_ignored_after_a_release_switch(
    monkeypatch,
) -> None:
    fake, calls, state = _window(
        monkeypatch, release=_release("9.9.10"), generation=5
    )
    fake._update_intent = "download"

    MainWindow._download_ready(
        fake, "C:/cache/ClipperSetup-9.9.9.exe", "a" * 64, 5, "9.9.9"
    )
    MainWindow._download_failed(fake, "network lost", 5, "9.9.9")

    assert fake.update_installer is None
    assert fake._update_intent == "download"
    assert state["label"] == ""


# --------------------------------------------------------------------------- #
# Download + staging runs on the download worker
# --------------------------------------------------------------------------- #
def test_compact_worker_stages_before_reporting_ready(monkeypatch) -> None:
    release = _release()
    archive = Path("C:/tmp/ClipperPayload-9.9.9.zip")
    transaction_root = Path("C:/ClipperData")
    stage_calls: list[tuple] = []
    statuses: list[str] = []
    ready: list[tuple] = []
    failed: list[str] = []

    monkeypatch.setattr(
        desktop.compact_offer,
        "download_offer",
        lambda candidate, **kwargs: (archive, {"added": 2}),
    )
    monkeypatch.setattr(
        desktop.compact_offer.update,
        "_default_state_root",
        lambda: transaction_root,
    )

    def stage(candidate, staged_archive, root):
        stage_calls.append((candidate, staged_archive, root))
        return {
            "complete": True,
            "verified_files": 2,
            "version": "9.9.9",
            "staging_root": str(transaction_root / "staged"),
        }

    monkeypatch.setattr(desktop.compact_offer, "stage_for_runner", stage)

    worker = CompactDownloadWorker(release)
    worker.status.connect(statuses.append)
    worker.ready.connect(
        lambda path, summary, staged: ready.append((path, summary, staged))
    )
    worker.failed.connect(failed.append)
    worker.run()

    assert failed == []
    assert stage_calls == [(release, archive, transaction_root)]
    assert ready and ready[0][0] == str(archive)
    assert ready[0][2]["complete"] is True
    assert any("Preparing" in text for text in statuses)


def test_compact_worker_refuses_an_incomplete_stage(monkeypatch) -> None:
    monkeypatch.setattr(
        desktop.compact_offer,
        "download_offer",
        lambda candidate, **kwargs: (Path("C:/tmp/payload.zip"), {}),
    )
    monkeypatch.setattr(
        desktop.compact_offer.update,
        "_default_state_root",
        lambda: Path("C:/ClipperData"),
    )
    monkeypatch.setattr(
        desktop.compact_offer,
        "stage_for_runner",
        lambda *args: {"complete": False, "verified_files": 0},
    )

    ready: list[tuple] = []
    failed: list[str] = []
    worker = CompactDownloadWorker(_release())
    worker.ready.connect(lambda *args: ready.append(args))
    worker.failed.connect(failed.append)
    worker.run()

    assert ready == []
    assert failed and "staged" in failed[0].lower()


def test_compact_ready_rejects_an_incomplete_stage_without_offering_install(
    monkeypatch,
) -> None:
    release = _release()
    fake, calls, state = _window(monkeypatch, release=release)
    fake.compact_offer = _offer()
    fake._update_intent = "compact_download"

    MainWindow._compact_ready(
        fake,
        "C:/tmp/payload.zip",
        {},
        {"complete": False, "verified_files": 0, "version": "9.9.9"},
        0,
    )

    assert fake._update_intent == "download"
    assert fake._compact_staged == {}
    assert state["action"] == "Download update"


def test_compact_ready_ignores_a_superseded_generation(monkeypatch) -> None:
    release = _release()
    fake, calls, state = _window(monkeypatch, release=release, generation=4)
    fake._update_intent = "download"

    MainWindow._compact_ready(
        fake,
        "C:/tmp/payload.zip",
        {},
        {"complete": True, "verified_files": 3, "version": "9.9.9"},
        3,
    )

    assert fake._update_intent == "download"
    assert fake._compact_staged == {}
    assert state["label"] == ""


# --------------------------------------------------------------------------- #
# Launch failures fall back before any restart
# --------------------------------------------------------------------------- #
def test_compact_install_without_a_runner_falls_back_before_restart(
    monkeypatch,
) -> None:
    release = _release()
    fake, calls, state = _window(monkeypatch, release=release)
    fake._compact_staged = {
        "complete": True,
        "verified_files": 3,
        "version": "9.9.9",
    }
    fake.compact_offer = _offer()
    fake._update_intent = "compact_install"

    monkeypatch.setattr(
        desktop.compact_offer.update,
        "_local_install_root",
        lambda: Path("C:/Programs/Clipper"),
    )

    def no_runner(*args, **kwargs):
        raise compact_offer.CompactOfferError("the stable runner is missing")

    monkeypatch.setattr(desktop.compact_offer, "hand_off_to_runner", no_runner)

    MainWindow._install_compact(fake, release)

    assert fake._update_shutdown is False
    assert not any(item[0] == "close" for item in calls)
    assert fake._update_intent == "download"
    assert fake._compact_staged == {}
    assert state["action"] == "Download update"
    assert any(
        item[0] == "status" and "runner is missing" in item[1] for item in calls
    )


def test_compact_install_launch_error_falls_back_before_restart(
    monkeypatch,
) -> None:
    release = _release()
    fake, calls, state = _window(monkeypatch, release=release)
    fake._compact_staged = {
        "complete": True,
        "verified_files": 3,
        "version": "9.9.9",
    }
    fake.compact_offer = _offer()
    fake._update_intent = "compact_install"

    monkeypatch.setattr(
        desktop.compact_offer.update,
        "_local_install_root",
        lambda: Path("C:/Programs/Clipper"),
    )
    monkeypatch.setattr(desktop.os, "getpid", lambda: 4242)
    monkeypatch.setattr(
        desktop.compact_offer,
        "hand_off_to_runner",
        lambda *args, **kwargs: {
            "runner": "C:/Programs/ClipperLauncher/ClipperLauncher.exe",
            "config": "C:/Programs/ClipperLauncher/launcher.json",
            "wait_pid": 4242,
        },
    )

    def denied(*args, **kwargs):
        raise OSError("access denied")

    monkeypatch.setattr(desktop, "subprocess", SimpleNamespace(Popen=denied))

    MainWindow._install_compact(fake, release)

    assert fake._update_shutdown is False
    assert not any(item[0] == "close" for item in calls)
    assert fake._update_intent == "download"
    assert fake._compact_staged == {}
    assert state["action"] == "Download update"
    assert any(
        item[0] == "status" and "access denied" in item[1] for item in calls
    )


def test_compact_install_without_a_verified_stage_never_starts_the_runner(
    monkeypatch,
) -> None:
    release = _release()
    fake, calls, state = _window(monkeypatch, release=release)
    fake._compact_staged = {"complete": False, "verified_files": 0}
    fake._update_intent = "compact_install"
    started: list[tuple] = []

    monkeypatch.setattr(
        desktop.compact_offer,
        "hand_off_to_runner",
        lambda *args, **kwargs: started.append((args, kwargs)),
    )

    MainWindow._install_compact(fake, release)

    assert started == []
    assert fake._update_shutdown is False
    assert state["action"] == "Download update"


# --------------------------------------------------------------------------- #
# Contract guard: heavy work is not in a GUI slot
# --------------------------------------------------------------------------- #
def test_gui_slots_never_build_the_offer_or_stage_the_tree() -> None:
    assert "build_offer(" not in inspect.getsource(MainWindow._update_found)
    assert "stage_for_runner(" not in inspect.getsource(MainWindow._compact_ready)
    assert "build_offer(" in inspect.getsource(UpdateCheckWorker.run)
    assert "stage_for_runner(" in inspect.getsource(CompactDownloadWorker.run)
