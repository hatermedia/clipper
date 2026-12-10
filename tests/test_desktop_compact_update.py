"""Desktop-only tests for the compact update path.

Everything here is synthetic and offscreen: no network, no installer, no real
install tree, no host app. The workers run their own ``run()`` synchronously so
the test observes exactly what the GUI would receive over the queued signals.
"""

from __future__ import annotations

import inspect
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

PySide6 = pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from clipper import compact_offer  # noqa: E402
import clipper.desktop as desktop  # noqa: E402
from clipper.desktop import (  # noqa: E402
    AutomaticFallbackWorker,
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


class _Settings:
    def __init__(self) -> None:
        self.values: dict[str, object] = {}

    def value(self, key: str, default: object = None) -> object:
        return self.values.get(key, default)

    def setValue(self, key: str, value: object) -> None:
        self.values[key] = value


def _outcome(
    version: str,
    status: str = "failed",
    *,
    applied: bool | None = None,
    relaunched: bool = False,
    recorded_at: float = 100.0,
    **extra: object,
) -> dict:
    if applied is None:
        applied = status == "applied"
    value = {
        "schema": 1,
        "kind": "compact-apply-outcome",
        "version": version,
        "base_version": "9.9.8",
        "status": status,
        "applied": applied,
        "relaunched": relaunched,
        "verified_files": 3,
        "detail": "OSError: C:\\Users\\secret\\Clipper\\payload.zip",
        "install_dir": "C:\\Users\\secret\\Clipper",
        "transaction_root": "C:\\Users\\secret\\ClipperData",
        "recorded_at": recorded_at,
    }
    value.update(extra)
    return value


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
        _compact_outcome_fallback_version="",
        _compact_outcome_message="",
        _compact_outcome_ack_value="",
        _update_fallback_state="",
        _fallback_attempt={},
        qsettings=_Settings(),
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
        "_compact_outcome_ack",
        "_ack_compact_outcome",
        "_set_compact_outcome_fallback",
        "_clear_compact_outcome_fallback",
        "_recognize_compact_outcome",
        "_compact_outcome_fallback_text",
        "_show_compact_outcome_fallback",
        "_surface_compact_outcome",
        "_update_action_clicked",
        "_download_ready",
        "_download_failed",
        "_download_progress",
        "_install_compact",
        "_automatic_fallback_decision",
        "_start_automatic_fallback",
        "_fallback_resolved",
        "_fallback_progress",
        "_fallback_ready",
        "_fallback_failed",
        "_launch_fallback_installer",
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
# Durable runner apply outcomes
# --------------------------------------------------------------------------- #
def test_failed_exact_version_outcome_routes_same_release_to_full_installer(
    monkeypatch,
) -> None:
    release = _release("99.0.0")
    fake, calls, state = _window(monkeypatch)
    outcome = _outcome("99.0.0", "failed", recorded_at=111.0)

    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )
    monkeypatch.setattr(
        desktop,
        "open_release_page",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("a failed outcome must not open a page by itself")
        ),
    )

    MainWindow._surface_compact_outcome(fake)

    assert fake._compact_outcome_fallback_version == "99.0.0"
    assert fake.qsettings.value("compact_outcome_fallback_version") == "99.0.0"
    assert fake.update_installer is None
    assert fake.update_download_worker is None
    statuses = [item[1] for item in calls if item[0] == "status"]
    assert statuses and "could not be installed" in statuses[-1]
    assert "secret" not in statuses[-1].lower()

    # The normal check then offers the same release, but only through the full
    # installer path. The compact payload is eligible and still ignored.
    MainWindow._update_found(fake, release, _offer(version="99.0.0"), 0)

    assert fake._update_intent == "download"
    assert fake.compact_offer is None
    assert state["action"] == "Download update"
    assert "smaller update could not be installed" in state["label"]
    assert "secret" not in state["tooltip"].lower()
    assert "C:\\" not in state["tooltip"]
    assert fake.update_installer is None
    assert fake.update_download_worker is None

    clicked: list[tuple[str, str]] = []
    fake._download_update = lambda target: clicked.append(("full", target.version))
    fake._download_compact = lambda target: clicked.append(("compact", target.version))
    MainWindow._update_action_clicked(fake)
    assert clicked == [("full", "99.0.0")]


def test_surface_reads_the_real_core_outcome_reader(tmp_path, monkeypatch) -> None:
    folder = tmp_path / "outcomes"
    folder.mkdir()
    (folder / "apply-99.0.0.json").write_text(
        json.dumps(_outcome("99.0.0", "failed", recorded_at=123.0)),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        desktop.compact_offer.update, "_default_state_root", lambda: tmp_path
    )
    fake, calls, state = _window(monkeypatch)

    MainWindow._surface_compact_outcome(fake)

    assert fake._compact_outcome_fallback_version == "99.0.0"
    assert any(
        item[0] == "status" and "could not be installed" in item[1] for item in calls
    )


def test_failed_outcome_with_release_already_selected_shows_full_prompt(
    monkeypatch,
) -> None:
    release = _release("99.0.0")
    fake, calls, state = _window(monkeypatch, release=release)
    fake._update_intent = "download"
    outcome = _outcome("99.0.0", "refused", recorded_at=112.0)

    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )

    MainWindow._surface_compact_outcome(fake)

    assert fake._update_intent == "download"
    assert fake.compact_offer is None
    assert state["action"] == "Download update"
    assert "refused during installation" in state["tooltip"]
    assert any(item[0] == "show_bar" for item in calls)
    assert fake.update_download_worker is None


def test_failed_outcome_surfaces_once_per_version_attempt(monkeypatch) -> None:
    fake, calls, state = _window(monkeypatch)
    outcome = _outcome("99.0.0", "failed", recorded_at=111.0)

    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )
    MainWindow._surface_compact_outcome(fake)
    first = [item for item in calls if item[0] == "status"]
    assert first

    MainWindow._surface_compact_outcome(fake)
    assert [item for item in calls if item[0] == "status"] == first

    # A later attempt for the same version has a new recorded_at, so it is a new
    # recognized result and may surface once again.
    newer_attempt = _outcome("99.0.0", "failed", recorded_at=222.0)
    monkeypatch.setattr(
        desktop.compact_offer,
        "latest_apply_outcome",
        lambda *args, **kwargs: newer_attempt,
    )
    MainWindow._surface_compact_outcome(fake)
    assert len([item for item in calls if item[0] == "status"]) == 2


def test_stale_outcome_never_blocks_a_newer_compact_offer(monkeypatch) -> None:
    release = _release("99.0.0")
    fake, calls, state = _window(monkeypatch)
    stale = _outcome("0.0.1", "failed", recorded_at=50.0)

    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: stale
    )
    MainWindow._surface_compact_outcome(fake)

    assert fake._compact_outcome_fallback_version == ""
    assert not [item for item in calls if item[0] == "status"]

    MainWindow._update_found(fake, release, _offer(version="99.0.0"), 0)

    assert fake._update_intent == "compact_download"
    assert fake.compact_offer is not None
    assert "smaller update" in state["label"]


@pytest.mark.parametrize(
    "outcome",
    [
        _outcome("99.0.0", "failed", applied=True),
        _outcome("99.0.0", "applied", applied=False),
        _outcome("not-a-version", "failed"),
        {**_outcome("99.0.0", "failed"), "schema": 2},
        {**_outcome("99.0.0", "failed"), "kind": "foreign"},
        {**_outcome("99.0.0", "failed"), "recorded_at": 0},
        {**_outcome("99.0.0", "failed"), "status": "maybe"},
        {**_outcome("99.0.0", "failed"), "relaunched": 1},
        {**_outcome("99.0.0", "failed"), "applied": 0},
    ],
)
def test_invalid_outcome_never_routes(monkeypatch, outcome) -> None:
    release = _release("99.0.0")
    fake, calls, state = _window(monkeypatch)

    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )
    MainWindow._surface_compact_outcome(fake)

    assert fake._compact_outcome_fallback_version == ""
    assert not [item for item in calls if item[0] == "status"]

    MainWindow._update_found(fake, release, _offer(version="99.0.0"), 0)

    assert fake._update_intent == "compact_download"
    assert fake.compact_offer is not None


def test_stale_failed_outcome_clears_a_persisted_fallback(monkeypatch) -> None:
    fake, calls, state = _window(monkeypatch)
    fake._compact_outcome_fallback_version = "0.0.1"
    fake._compact_outcome_message = "old failure"
    fake.qsettings.setValue("compact_outcome_fallback_version", "0.0.1")
    stale = _outcome("0.0.1", "failed", recorded_at=60.0)

    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: stale
    )
    MainWindow._surface_compact_outcome(fake)

    assert fake._compact_outcome_fallback_version == ""
    assert fake._compact_outcome_message == ""
    assert fake.qsettings.value("compact_outcome_fallback_version") == ""
    assert not [item for item in calls if item[0] == "status"]


def test_newer_release_clears_a_failed_fallback_and_offers_compact(
    monkeypatch,
) -> None:
    release = _release("99.0.0")
    fake, calls, state = _window(monkeypatch)
    fake._compact_outcome_fallback_version = "9.0.0"
    fake._compact_outcome_message = "old failure"
    fake.qsettings.setValue("compact_outcome_fallback_version", "9.0.0")

    MainWindow._update_found(fake, release, _offer(version="99.0.0"), 0)

    assert fake._compact_outcome_fallback_version == ""
    assert fake.qsettings.value("compact_outcome_fallback_version") == ""
    assert fake._update_intent == "compact_download"
    assert "smaller update" in state["label"]


def test_successful_outcome_clears_fallback_and_keeps_normal_offer(
    monkeypatch,
) -> None:
    fake, calls, state = _window(monkeypatch)
    fake._compact_outcome_fallback_version = "99.0.0"
    fake._compact_outcome_message = "old compact failure"
    fake._update_intent = "download"
    success = _outcome(
        desktop.__version__,
        "applied",
        applied=True,
        relaunched=True,
        recorded_at=300.0,
    )
    messages: list[tuple] = []

    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: success
    )
    monkeypatch.setattr(
        desktop, "show_message", lambda *args, **kwargs: messages.append((args, kwargs))
    )

    MainWindow._surface_compact_outcome(fake)

    assert fake._compact_outcome_fallback_version == ""
    assert fake._compact_outcome_message == ""
    assert fake.qsettings.value("compact_outcome_fallback_version") == ""
    assert messages == []

    release = _release("99.0.0")
    MainWindow._update_found(fake, release, _offer(version="99.0.0"), 0)
    assert fake._update_intent == "compact_download"
    assert "smaller update" in state["label"]


def test_acknowledged_success_still_clears_a_persisted_fallback(
    monkeypatch,
) -> None:
    fake, calls, state = _window(monkeypatch)
    success = _outcome(
        desktop.__version__,
        "applied",
        applied=True,
        relaunched=True,
        recorded_at=301.0,
    )
    fake._compact_outcome_fallback_version = "99.0.0"
    fake._compact_outcome_message = "old compact failure"
    fake._ack_compact_outcome(f"{desktop.__version__}|301.000000|applied")

    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: success
    )
    MainWindow._surface_compact_outcome(fake)

    assert fake._compact_outcome_fallback_version == ""
    assert fake.qsettings.value("compact_outcome_fallback_version") == ""


def test_applied_without_relaunch_surfaces_once_and_never_falls_back(
    monkeypatch,
) -> None:
    fake, calls, state = _window(monkeypatch)
    messages: list[tuple] = []
    outcome = _outcome(
        desktop.__version__,
        "applied",
        applied=True,
        relaunched=False,
        recorded_at=400.0,
    )

    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )
    monkeypatch.setattr(
        desktop, "show_message", lambda *args, **kwargs: messages.append((args, kwargs))
    )

    MainWindow._surface_compact_outcome(fake)
    assert len(messages) == 1
    rendered = " ".join(str(part) for part in messages[0])
    assert "could not restart automatically" in rendered
    assert "secret" not in rendered.lower()
    assert fake._compact_outcome_fallback_version == ""
    assert fake.update_download_worker is None

    MainWindow._surface_compact_outcome(fake)
    assert len(messages) == 1


def test_outcome_fallback_never_bypasses_the_signed_full_installer() -> None:
    fallback = inspect.getsource(MainWindow._show_compact_outcome_fallback)
    surface = inspect.getsource(MainWindow._surface_compact_outcome)
    assert "download_installer" not in fallback
    assert "launch_installer" not in fallback
    assert "verified_installer_digest" not in fallback
    assert "_download_update(" not in surface
    assert "_download_compact(" not in surface
    assert "_install_compact(" not in surface
    assert "launch_installer" not in surface
    assert "UpdateDownloadWorker" in inspect.getsource(MainWindow._download_update)
    assert "download_installer" in inspect.getsource(desktop.UpdateDownloadWorker.run)
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "QTimer.singleShot(600, self._surface_compact_outcome)" in source


# --------------------------------------------------------------------------- #
# Automatic signed full-installer fallback
# --------------------------------------------------------------------------- #
def _correlated_outcome(
    version: str = "99.0.0",
    *,
    attempt_id: str = "12345678-1234-4234-8234-123456789abc",
    install_state: str = "unchanged",
    recorded_at: float | None = None,
    **extra: object,
) -> dict:
    if recorded_at is None:
        recorded_at = time.time()
    value = _outcome(version, "failed", recorded_at=recorded_at, **extra)
    value.update(
        {
            "attempt_id": attempt_id,
            "envelope_digest": "a" * 64,
            "install_state": install_state,
            "base_version": desktop.__version__,
            "transaction_root": "C:/ClipperData",
            "install_dir": "C:/Programs/Clipper",
        }
    )
    return value


def _consent(version: str = "99.0.0", *, created_at: float | None = None) -> dict:
    if created_at is None:
        created_at = time.time()
    return {
        "attempt_id": "12345678-1234-4234-8234-123456789abc",
        "version": version,
        "base_version": desktop.__version__,
        "tag": f"v{version}",
        "envelope_digest": "a" * 64,
        "created_at": created_at,
        "install_root": "C:/Programs/Clipper",
        "transaction_root": "C:/ClipperData",
    }


def _proof_ok(monkeypatch, *, busy: bool = False, settled: bool = True) -> None:
    monkeypatch.setattr(desktop, "is_installed_build", lambda: True)
    monkeypatch.setattr(
        desktop, "installed_release_proof", lambda: (Path("C:/Programs/Clipper"), desktop.__version__)
    )
    monkeypatch.setattr(
        desktop.compact_offer,
        "transaction_settled",
        lambda *args, **kwargs: (settled, "" if settled else "busy"),
    )


def test_known_safe_outcome_starts_the_consented_full_fallback(monkeypatch) -> None:
    fake, calls, state = _window(monkeypatch)
    outcome = _correlated_outcome()
    consent = _consent()
    started: list[tuple] = []
    consumed: list[dict] = []

    _proof_ok(monkeypatch)
    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )
    monkeypatch.setattr(
        desktop.compact_offer, "find_fallback_attempt", lambda *args, **kwargs: consent
    )
    monkeypatch.setattr(
        desktop.compact_offer,
        "consume_fallback_attempt",
        lambda attempt, *args, **kwargs: consumed.append(attempt) or True,
    )
    fake._start_automatic_fallback = lambda attempt, result: started.append(
        (attempt, result)
    )

    MainWindow._surface_compact_outcome(fake)

    assert consumed == [consent]
    assert started and started[0][0]["attempt_id"] == consent["attempt_id"]
    assert fake._compact_outcome_fallback_version == ""
    # The automatic attempt is acknowledged so a relaunch stays quiet.
    assert fake._compact_outcome_ack() == (
        f"99.0.0|{outcome['recorded_at']:.6f}|failed"
    )


def test_unresolved_outcome_spends_consent_and_keeps_manual_fallback(
    monkeypatch,
) -> None:
    fake, calls, state = _window(monkeypatch)
    outcome = _correlated_outcome(install_state="unresolved")
    consent = _consent()
    consumed: list[dict] = []
    started: list[tuple] = []

    _proof_ok(monkeypatch)
    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )
    monkeypatch.setattr(
        desktop.compact_offer, "find_fallback_attempt", lambda *args, **kwargs: consent
    )
    monkeypatch.setattr(
        desktop.compact_offer,
        "consume_fallback_attempt",
        lambda attempt, *args, **kwargs: consumed.append(attempt) or True,
    )
    fake._start_automatic_fallback = lambda attempt, result: started.append(attempt)

    MainWindow._surface_compact_outcome(fake)

    assert started == []
    assert consumed == [consent], "an unsafe outcome must never auto-retry later"
    assert fake._compact_outcome_fallback_version == "99.0.0"
    assert any(
        item[0] == "status" and "could not be installed" in item[1] for item in calls
    )


def test_busy_transaction_keeps_fresh_consent_and_offers_the_manual_path(
    monkeypatch,
) -> None:
    fake, calls, state = _window(monkeypatch, release=_release("99.0.0"))
    outcome = _correlated_outcome()
    consent = _consent()
    consumed: list[dict] = []
    started: list[tuple] = []

    _proof_ok(monkeypatch, settled=False)
    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )
    monkeypatch.setattr(
        desktop.compact_offer, "find_fallback_attempt", lambda *args, **kwargs: consent
    )
    monkeypatch.setattr(
        desktop.compact_offer,
        "consume_fallback_attempt",
        lambda attempt, *args, **kwargs: consumed.append(attempt) or True,
    )
    fake._start_automatic_fallback = lambda attempt, result: started.append(attempt)

    MainWindow._surface_compact_outcome(fake)

    assert started == []
    assert consumed == [], "a busy transaction is retryable; do not spend consent"
    assert fake._compact_outcome_fallback_version == "99.0.0"
    assert any(item[0] == "show_bar" for item in calls)


def test_setup_interrupted_marker_pauses_compact_with_clear_copy(monkeypatch) -> None:
    fake, calls, state = _window(monkeypatch)
    outcome = _correlated_outcome()
    consent = _consent()
    consumed: list[dict] = []
    started: list[tuple] = []

    _proof_ok(monkeypatch)
    monkeypatch.setattr(
        desktop.compact_offer,
        "transaction_settled",
        lambda *args, **kwargs: (False, "setup-interrupted"),
    )
    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )
    monkeypatch.setattr(
        desktop.compact_offer, "find_fallback_attempt", lambda *args, **kwargs: consent
    )
    monkeypatch.setattr(
        desktop.compact_offer,
        "consume_fallback_attempt",
        lambda attempt, *args, **kwargs: consumed.append(attempt) or True,
    )
    fake._start_automatic_fallback = lambda attempt, result: started.append(attempt)

    MainWindow._surface_compact_outcome(fake)

    assert started == []
    assert consumed == [consent]
    assert "paused" in state["label"]
    assert fake._compact_outcome_fallback_version == "99.0.0"
    assert state["action"] == "View release"


def test_consent_already_claimed_by_another_launch_stays_silent(monkeypatch) -> None:
    fake, calls, state = _window(monkeypatch)
    outcome = _correlated_outcome()
    consent = _consent()
    started: list[tuple] = []

    _proof_ok(monkeypatch)
    monkeypatch.setattr(
        desktop.compact_offer, "latest_apply_outcome", lambda *args, **kwargs: outcome
    )
    monkeypatch.setattr(
        desktop.compact_offer, "find_fallback_attempt", lambda *args, **kwargs: consent
    )
    monkeypatch.setattr(
        desktop.compact_offer,
        "consume_fallback_attempt",
        lambda attempt, *args, **kwargs: False,
    )
    monkeypatch.setattr(
        desktop.compact_offer,
        "fallback_attempt_pending",
        lambda attempt, *args, **kwargs: False,
    )
    fake._start_automatic_fallback = lambda attempt, result: started.append(attempt)

    MainWindow._surface_compact_outcome(fake)

    assert started == []
    assert fake._compact_outcome_fallback_version == ""
    assert not [item for item in calls if item[0] == "status"]


def _base_proof(
    consent: dict,
    *,
    installer_digest: str = "b" * 64,
    envelope_digest: str = "a" * 64,
):
    return compact_offer.BaseParityProof(
        envelope_path="C:/ClipperData/ClipperPayload-99.0.0.json",
        envelope_sha256=envelope_digest,
        base_version=consent["base_version"],
        target_version=consent["version"],
        install_root=consent["install_root"],
        transaction_root=consent["transaction_root"],
        verified_files=10,
        installer_name="ClipperSetup-99.0.0.exe",
        installer_sha256=installer_digest,
        lock_path="C:/ClipperData/transaction.lock",
        journal_path="C:/ClipperData/activation.json",
        marker_path="C:/ClipperData/setup-interlock.json",
        claim_path="C:/ClipperData/setup-claim.txt",
        target_manifest_sha256="c" * 64,
        setup_interlock_protocol=1,
        journal_sha256="",
    )


def test_automatic_fallback_worker_refuses_a_replaced_release(monkeypatch) -> None:
    wrong = _release("99.0.1")
    ready: list[object] = []
    failed: list[str] = []

    monkeypatch.setattr(desktop, "fetch_release_by_tag", lambda tag: wrong)
    worker = AutomaticFallbackWorker(
        attempt=_consent(), correlation=_correlated_outcome(), generation=3
    )
    worker.ready.connect(ready.append)
    worker.failed.connect(failed.append)
    worker.run()

    assert ready == []
    assert failed and "no longer matches" in failed[0]


def test_automatic_fallback_worker_emits_only_verified_installer(monkeypatch) -> None:
    release = _release("99.0.0")
    consent = _consent()
    downloads: list[tuple] = []
    ready: list[object] = []
    proof = _base_proof(consent)

    monkeypatch.setattr(desktop, "fetch_release_by_tag", lambda tag: release)
    monkeypatch.setattr(
        desktop,
        "download_installer",
        lambda candidate, **kwargs: downloads.append(candidate)
        or Path("C:/cache/ClipperSetup-99.0.0.exe"),
    )
    monkeypatch.setattr(desktop, "verified_installer_digest", lambda path: "b" * 64)
    monkeypatch.setattr(desktop, "save_pending_update", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        desktop.compact_offer,
        "prove_authenticated_base_parity",
        lambda *args, **kwargs: (proof, ""),
    )
    monkeypatch.setattr(
        desktop.compact_offer, "transaction_settled", lambda *args, **kwargs: (True, "")
    )

    worker = AutomaticFallbackWorker(
        attempt=consent, correlation=_correlated_outcome(), generation=4
    )
    worker.ready.connect(ready.append)
    worker.failed.connect(lambda message: (_ for _ in ()).throw(AssertionError(message)))
    worker.run()

    assert downloads == [release]
    assert ready and ready[0]["digest"] == "b" * 64
    assert ready[0]["installer"].endswith("ClipperSetup-99.0.0.exe")
    assert ready[0]["proof"]["envelope_sha256"] == "a" * 64


def test_automatic_fallback_worker_rebinds_to_authenticated_installer(
    monkeypatch,
) -> None:
    release = _release("99.0.0")
    consent = _consent()
    proof = _base_proof(consent)
    failed: list[str] = []

    monkeypatch.setattr(desktop, "fetch_release_by_tag", lambda tag: release)
    monkeypatch.setattr(
        desktop,
        "download_installer",
        lambda candidate, **kwargs: Path("C:/cache/ClipperSetup-99.0.0.exe"),
    )
    monkeypatch.setattr(desktop, "verified_installer_digest", lambda path: "d" * 64)
    monkeypatch.setattr(desktop, "save_pending_update", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        desktop.compact_offer,
        "prove_authenticated_base_parity",
        lambda *args, **kwargs: (proof, ""),
    )
    monkeypatch.setattr(
        desktop.compact_offer, "transaction_settled", lambda *args, **kwargs: (True, "")
    )

    worker = AutomaticFallbackWorker(
        attempt=consent, correlation=_correlated_outcome(), generation=5
    )
    worker.ready.connect(lambda payload: (_ for _ in ()).throw(AssertionError(payload)))
    worker.failed.connect(failed.append)
    worker.run()

    assert failed and "did not match the signed release" in failed[0]


def test_fallback_ready_passes_the_proven_interlock_to_setup(monkeypatch) -> None:
    fake, calls, state = _window(monkeypatch)
    consent = _consent()
    fake._fallback_attempt = consent
    release = _release("99.0.0")
    proof = _base_proof(consent)
    launches: list[tuple] = []

    monkeypatch.setattr(desktop, "save_pending_update", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        desktop,
        "launch_installer",
        lambda installer, **kwargs: launches.append((installer, kwargs)),
    )

    MainWindow._fallback_ready(
        fake,
        {
            "release": release,
            "installer": "C:/cache/ClipperSetup-99.0.0.exe",
            "digest": "b" * 64,
            "proof": proof.as_interlock(),
            "generation": 0,
        },
        0,
    )

    assert launches and launches[0][1]["interlock"] == proof.as_interlock()
    assert launches[0][1]["automatic"] is False
    assert launches[0][1]["progress"] is True


def test_fallback_ready_refuses_a_proof_for_another_consent(monkeypatch) -> None:
    fake, calls, state = _window(monkeypatch)
    consent = _consent()
    fake._fallback_attempt = consent
    release = _release("99.0.0")
    proof = _base_proof(consent, envelope_digest="e" * 64)
    launches: list[tuple] = []

    monkeypatch.setattr(desktop, "save_pending_update", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        desktop,
        "launch_installer",
        lambda installer, **kwargs: launches.append((installer, kwargs)),
    )
    monkeypatch.setattr(desktop, "show_message", lambda *args, **kwargs: None)

    MainWindow._fallback_ready(
        fake,
        {
            "release": release,
            "installer": "C:/cache/ClipperSetup-99.0.0.exe",
            "digest": "b" * 64,
            "proof": proof.as_interlock(),
            "generation": 0,
        },
        0,
    )

    assert launches == []
    assert fake._update_fallback_state == "failed"
    assert "did not start" in state["label"]


def test_fallback_ready_refuses_a_proof_without_the_signed_protocol(
    monkeypatch,
) -> None:
    fake, calls, state = _window(monkeypatch)
    consent = _consent()
    fake._fallback_attempt = consent
    release = _release("99.0.0")
    proof = _base_proof(consent)
    interlock = proof.as_interlock()
    interlock["setup_interlock_protocol"] = ""
    launches: list[tuple] = []

    monkeypatch.setattr(desktop, "save_pending_update", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        desktop,
        "launch_installer",
        lambda installer, **kwargs: launches.append((installer, kwargs)),
    )
    monkeypatch.setattr(desktop, "show_message", lambda *args, **kwargs: None)

    MainWindow._fallback_ready(
        fake,
        {
            "release": release,
            "installer": "C:/cache/ClipperSetup-99.0.0.exe",
            "digest": "b" * 64,
            "proof": interlock,
            "generation": 0,
        },
        0,
    )

    assert launches == []
    assert fake._update_fallback_state == "failed"
    assert "did not start" in state["label"]


# --------------------------------------------------------------------------- #
# Contract guard: heavy work is not in a GUI slot
# --------------------------------------------------------------------------- #
def test_gui_slots_never_build_the_offer_or_stage_the_tree() -> None:
    assert "build_offer(" not in inspect.getsource(MainWindow._update_found)
    assert "stage_for_runner(" not in inspect.getsource(MainWindow._compact_ready)
    assert "build_offer(" in inspect.getsource(UpdateCheckWorker.run)
    assert "stage_for_runner(" in inspect.getsource(CompactDownloadWorker.run)
