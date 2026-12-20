"""Native Qt desktop app for Clipper.

This is the primary Windows experience: native folder picker, drag-and-drop,
GPU/NVENC toggle, CPU caps, low-power mode, previews, and export without a
browser or a permanently open command prompt.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import traceback
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Callable

# Windows Media Foundation is the native backend and avoids FFmpeg plugin
# crashes on some NVIDIA-trimmed captures. Must be set before QtMultimedia loads.
if os.name == "nt":
    os.environ.setdefault("QT_MEDIA_BACKEND", "windows")

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSettings,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Property,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTextBrowser,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .ai_setup import (
    launch_ollama_server,
    ollama_executable,
    stop_ollama_server,
)
from .config import (
    Cancelled,
    ClipperError,
    DetectionSettings,
    ai_confidence_for_sensitivity,
    default_threads,
    find_ffmpeg,
    normalize_server_url,
    server_url_is_local,
    server_url_is_plaintext_remote,
    set_low_priority,
)
from .detect.ai import (
    OLLAMA_URL,
    is_supported_vision_model,
    ollama_status,
    stop_runtime,
    unload_model,
)
from .detect.llama_runtime import (
    LFM3_OMNI_2B,
    MODELS,
    RUNTIME_FILES,
    ModelSpec,
    install_model,
    install_runtime,
    model_ready,
    runtime_ready,
)
from .desktop_theme import COLORS, SIZE, SPACE, TYPE, build_stylesheet
from .ffmpeg import (
    FFmpegError,
    ffmpeg_version,
    nvenc_available,
    nvidia_memory_mb,
    terminate_active_processes,
)
from .gameguard import detect_running_game
from .library import (
    ClipLibrary,
    LibraryError,
    library_dir,
    preview_dir as library_preview_dir,
)
from .models import AnalysisSummary, ClipWindow, FileAnalysis
from .pipeline import (
    ExportCancelled,
    ExportResult,
    analyze_target,
    export_analysis,
    scan_inputs,
)
from .presets import DEFAULT_TEMPLATE, preset_choices, preset_for
from .watch import (
    DONE,
    FAILED,
    RUNNING,
    QueueJob,
    ScanWorkflow,
    WorkflowError,
    is_system_idle,
)
from . import compact_offer
from .update import (
    ReleaseInfo,
    UpdateError,
    UpdateNotVerified,
    cached_installer_path,
    check_with_cache,
    cleanup_download,
    download_installer,
    fetch_release_by_tag,
    installed_release_proof,
    installer_asset_name,
    is_installed_build,
    installer_progress_supported,
    launch_installer,
    load_pending_update,
    open_release_page,
    pending_update_status,
    save_pending_update,
    signature_enforced,
    verified_installer_digest,
    verify_pending_update,
    version_is_newer,
)

ASSET_DIR = Path(__file__).resolve().parent / "assets"
VIDEO_ICON = ASSET_DIR / "icon.png"
TOGGLE_ON_ICON = (ASSET_DIR / "toggle_on.png").as_posix()
TOGGLE_OFF_ICON = (ASSET_DIR / "toggle_off.png").as_posix()
CHEVRON_DOWN_ICON = (ASSET_DIR / "chevron_down.png").as_posix()
CHEVRON_UP_ICON = (ASSET_DIR / "chevron_up.png").as_posix()
ROLE_PREVIEW = int(Qt.UserRole)
ROLE_VIDEO = ROLE_PREVIEW + 1
ROLE_START = ROLE_PREVIEW + 2
ROLE_END = ROLE_PREVIEW + 3
ROLE_INDEX = ROLE_PREVIEW + 4
ROLE_NAME = ROLE_PREVIEW + 5
ROLE_CLIP_ID = ROLE_PREVIEW + 6
ROLE_ERROR = ROLE_PREVIEW + 7
ROLE_CLIP = ROLE_PREVIEW + 8
CONNECT_SERVER = "__connect_local_server__"
SERVER_PREFIX = "server:"


# The shared theme in ``desktop_theme`` owns every palette, type, spacing, and
# control rule. One scoped rule stays here because it depends on a widget this
# module draws itself. ``TITLEBAR_QSS`` is the custom caption contract: the drag
# strip keeps the theme hairline, and the hit-test below keys off the laid-out
# header of exactly this ``QWidget#TitleBar`` instance. It is applied to that
# widget, not globally.
TITLEBAR_QSS = f"""
QWidget#TitleBar {{
    background: transparent;
    border: 0;
    border-bottom: {SIZE.border}px solid {COLORS.divider};
}}
"""

# Layout fractions from DESIGN.md section 3. The outer splitter is results-first:
# the inspector is 340 to 460 and the results column keeps a 600 DIP floor.
INSPECTOR_MIN_WIDTH = 340
INSPECTOR_MAX_WIDTH = 460
INSPECTOR_INITIAL_WIDTH = 380
RESULTS_MIN_WIDTH = 600
# Preview grows through the detail splitter, never by a fixed cap. 240 DIP is the
# design target and the representative 1280x840 window reaches it, because the
# results column there is tall enough for four table rows, the export form, and a
# 240 preview at once.
#
# At 1120x720 the arithmetic does not close: the results column is 636 DIP, the
# fixed chrome is the heading row, the compact export form, and the status row,
# and the table floor is four full 32-ish DIP rows. That leaves about 110 DIP for
# the viewer. The splitter resolves it in that order: rows are the product, so
# the table floor is never traded for preview height, and the preview takes every
# remaining DIP up to 240. This is measured, not assumed; see the change note in
# docs/UI_AUDIT.md for both sizes.
SUPPORTED_PREVIEW_MIN_HEIGHT = 240
COMPACT_PREVIEW_MIN_HEIGHT = 96
DETAIL_INITIAL_SHARE = (62, 38)
# At or below this window height the export form starts collapsed so the list
# keeps four full rows and the viewer reaches 240 DIP. 840 is representative.
COMPACT_EXPORT_HEIGHT = 800


class AnalyzeWorker(QThread):
    progress = Signal(float, str)
    file_done = Signal(object)
    done = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        path: str,
        settings: DetectionSettings,
        recursive: bool,
        preview_dir: Path,
        exclude: Path | None = None,
    ) -> None:
        super().__init__()
        self.path = path
        self.settings = settings
        self.recursive = recursive
        self.preview_dir = preview_dir
        self.exclude = exclude
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def _progress(self, fraction: float, message: str) -> None:
        if self._cancel:
            raise Cancelled("cancelled")
        self.progress.emit(fraction, message)

    def run(self) -> None:
        try:
            summary = analyze_target(
                self.path,
                self.settings,
                recursive=self.recursive,
                preview_dir=self.preview_dir,
                exclude=self.exclude,
                progress=self._progress,
                on_file_done=self.file_done.emit,
            )
            self.done.emit(summary)
        except Cancelled:
            self.failed.emit("Cancelled")
        except Exception as exc:
            self.failed.emit(str(exc))


class ExportWorker(QThread):
    progress = Signal(float, str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        summary: AnalysisSummary,
        output_dir: str,
        threads: int,
        *,
        preset_id: str = "lossless",
        filename_template: str = DEFAULT_TEMPLATE,
        reframe_mode: str = "auto",
    ) -> None:
        super().__init__()
        self.summary = summary
        self.output_dir = output_dir
        self.threads = threads
        self.preset_id = preset_id
        self.filename_template = filename_template
        self.reframe_mode = reframe_mode
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def _cancelled(self) -> bool:
        return self._cancel.is_set() or self.isInterruptionRequested()

    def _progress(self, fraction: float, message: str) -> None:
        if self._cancelled():
            raise Cancelled("cancelled")
        self.progress.emit(fraction, message)

    def run(self) -> None:
        try:
            result = export_analysis(
                self.summary,
                output_dir=self.output_dir,
                progress=self._progress,
                threads=self.threads,
                export_preset=preset_for(self.preset_id),
                filename_template=self.filename_template,
                reframe_mode=self.reframe_mode,
                cancel=self._cancelled,
            )
            self.done.emit(result)
        except ExportCancelled as exc:
            # Clips finished before the stop are already published; surface
            # them through the normal result channel instead of discarding
            # them as a bare failure.
            self.done.emit(getattr(exc, "result", ExportResult()))
        except Cancelled:
            self.failed.emit("Cancelled")
        except Exception as exc:
            self.failed.emit(str(exc))


class UpdateCheckWorker(QThread):
    """Find a newer release and decide the compact offer in the background.

    ``check_with_cache`` performs bounded network I/O, and
    ``compact_offer.build_offer`` may fetch signed metadata and hash the local
    install tree. Neither belongs on the GUI thread, so both run here and the
    result is delivered as one ``(release, offer)`` pair. The offer is ``None``
    for every ordinary "not available" case; the GUI then keeps the normal
    full-installer prompt.
    """

    found = Signal(object, object)
    failed = Signal(str)
    status = Signal(str)

    def __init__(self, force: bool = False) -> None:
        super().__init__()
        self.force = force

    def run(self) -> None:
        try:
            release, _cached = check_with_cache(force=self.force)
            if self.isInterruptionRequested():
                return
            offer = None
            if release is not None:
                self.status.emit("Checking update options\u2026")
                try:
                    offer = compact_offer.build_offer(release)
                except Exception:  # noqa: BLE001 - ineligible means full installer
                    offer = None
                if self.isInterruptionRequested():
                    return
            self.found.emit(release, offer)
        except UpdateError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(str(exc))


class UpdateDownloadWorker(QThread):
    progress = Signal(int, int)
    ready = Signal(str, object)
    failed = Signal(str)

    def __init__(self, release: ReleaseInfo) -> None:
        super().__init__()
        self.release = release

    def run(self) -> None:
        try:
            path = download_installer(
                self.release,
                destination=cached_installer_path(self.release),
                progress=self._progress,
            )
            # download_installer registers the official signed-checksum-verified
            # bytes in this process, so hand that digest to the GUI:
            # an immediate "Restart and install" then needs no second network
            # round trip and no fresh-download retry reset.
            digest = verified_installer_digest(path) or ""
            self.ready.emit(str(path), digest)
        except UpdateError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(str(exc))

    def _progress(self, done: int, total: int) -> None:
        if self.isInterruptionRequested():
            raise UpdateError("Download cancelled.")
        self.progress.emit(done, total)


class CompactDownloadWorker(QThread):
    """Download, verify, and stage the compact payload off the GUI thread.

    Trust comes from the signed checksums inside
    :func:`clipper.update.download_compact_payload`; staging writes only under
    the transaction root via :func:`compact_offer.stage_for_runner`. This worker
    never touches the install directory, and it reports ``ready`` only after the
    staged tree is complete and verified.
    """

    progress = Signal(int, int)
    status = Signal(str)
    ready = Signal(str, object, object)
    failed = Signal(str)

    def __init__(self, release: ReleaseInfo) -> None:
        super().__init__()
        self.release = release

    def run(self) -> None:
        try:
            archive, summary = compact_offer.download_offer(
                self.release, progress=self._progress
            )
            if self.isInterruptionRequested():
                return
            self.status.emit("Preparing the smaller update\u2026")
            staged = compact_offer.stage_for_runner(
                self.release,
                archive,
                compact_offer.update._default_state_root(),
            )
            if self.isInterruptionRequested():
                return
            if not isinstance(staged, dict) or not staged.get("complete"):
                raise compact_offer.CompactOfferError(
                    "The smaller update could not be staged completely."
                )
            if int(staged.get("verified_files") or 0) <= 0:
                raise compact_offer.CompactOfferError(
                    "The smaller update staged no verified files."
                )
            # Negotiate the optional launcher flags once, off the GUI thread. An
            # old launcher answers nothing, so the handoff stays exactly as it
            # was before this interface existed.
            install_root = str(staged.get("install_root") or "").strip()
            capabilities: list[str] = []
            if install_root:
                try:
                    capabilities = sorted(
                        compact_offer.launcher_capabilities(Path(install_root))
                    )
                except Exception:  # noqa: BLE001 - probing never blocks an offer
                    capabilities = []
            staged = dict(staged)
            staged["launcher_capabilities"] = capabilities
            self.ready.emit(str(archive), summary, staged)
        except Exception as exc:  # noqa: BLE001 - any failure falls back
            self.failed.emit(str(exc))

    def _progress(self, done: int, total: int) -> None:
        if self.isInterruptionRequested():
            raise UpdateError("Download cancelled.")
        self.progress.emit(done, total)


class AutomaticFallbackWorker(QThread):
    """Prove, download, and re-prove the full signed installer for one consent.

    It is only started after the app has cheaply matched a specific compact
    attempt to a fresh consent record. The heavy, fail-closed gates run here, off
    the Qt UI thread:

    1. the Ed25519-signed envelope/checksums and the complete live install tree
       are verified against the signed base manifest (existing update_recovery);
    2. the consented tag is resolved through the pinned GitHub API and its
       installer digest is bound to the authenticated signed checksums;
    3. after download, the same full proof is repeated immediately before the
       handoff, and the installer bytes must match the digest the authenticated
       signed sums named.

    Trust is the release's Ed25519-signed ``SHA256SUMS`` plus the pinned key.
    Authenticode is not required for shipped artifacts (``UPDATE_PUBLISHER`` is
    empty); it remains an optional extra when configured. It never launches
    anything. A failure is terminal for this consent: the record was consumed
    before this worker started, so a later launch can only offer the manual full
    installer.
    """

    progress = Signal(int, int)
    status = Signal(str)
    resolved = Signal(object)
    ready = Signal(object)
    failed = Signal(str)

    def __init__(
        self, *, attempt: dict, correlation: dict, generation: int
    ) -> None:
        super().__init__()
        self.attempt = attempt if isinstance(attempt, dict) else {}
        self.correlation = correlation if isinstance(correlation, dict) else {}
        self.generation = generation

    def _prove(self, installer_name: str = ""):
        return compact_offer.prove_authenticated_base_parity(
            self.attempt,
            self.correlation,
            installer_name=installer_name,
        )

    def _settled(self) -> bool:
        try:
            settled, _reason = compact_offer.transaction_settled(
                str(self.attempt.get("transaction_root") or "")
            )
        except Exception:  # noqa: BLE001 - uncertainty is never settled
            return False
        return bool(settled)

    def run(self) -> None:
        try:
            tag = str(self.attempt.get("tag") or "")
            consented_version = str(self.attempt.get("version") or "")
            release = fetch_release_by_tag(tag)
            if release.version != consented_version or release.tag != tag:
                raise UpdateError(
                    "The published release no longer matches the update that "
                    "was consented to."
                )
            if not release.has_installer:
                raise UpdateError(
                    "The consented release has no Windows installer to fall "
                    "back to."
                )
            try:
                installer_name = installer_asset_name(
                    release.installer_name, release.version
                )
            except UpdateError as exc:
                raise UpdateError(
                    "The consented release installer name is unusable."
                ) from exc
            if self.isInterruptionRequested():
                return

            # Heavy proof before any installer bytes are downloaded.
            proof, reason = self._prove(installer_name)
            if proof is None:
                if reason in (
                    "setup-interlock-unsupported",
                    "interlock-path-not-claim-safe",
                ):
                    self.failed.emit(
                        "The approved update cannot use the automatic Setup "
                        "hand-off, so the full installer was not started. Use the "
                        "full installer download instead."
                    )
                else:
                    self.failed.emit(
                        "The installed copy no longer matches the signed base "
                        "update, so the full installer did not start."
                    )
                return

            if not proof.installer_sha256:
                self.failed.emit(
                    "The approved update does not name a full installer, so it "
                    "was not started."
                )
                return
            if not self._settled():
                self.failed.emit(
                    "Another update started while the fallback was being "
                    "prepared, so the full installer did not start."
                )
                return
            self.resolved.emit({"release": release, "generation": self.generation})

            path = download_installer(
                release,
                destination=cached_installer_path(release),
                progress=self._progress,
            )
            digest = (verified_installer_digest(path) or "").lower()
            if not digest:
                raise UpdateError("The full installer could not be verified.")
            if digest != proof.installer_sha256.lower():
                self.failed.emit(
                    "The full installer did not match the signed release that "
                    "was approved, so it was not started."
                )
                return
            # Record the pending update off the UI thread; this hashes the
            # installer again and is exactly the durability a manual download
            # writes. It never makes bytes trusted by itself.
            try:
                save_pending_update(release, path, verified=True)
            except (UpdateError, OSError):
                pass

            # Re-prove complete base parity as close to the handoff as possible,
            # then require the helper's interlock to hold the same transaction
            # lock across Setup itself.
            final, _reason = self._prove(installer_name)
            if final is None:
                self.failed.emit(
                    "The installed copy changed before the full installer could "
                    "start, so it was not started."
                )
                return
            if (
                final.installer_sha256.lower() != proof.installer_sha256.lower()
                or final.envelope_sha256 != proof.envelope_sha256
                or final.journal_sha256 != proof.journal_sha256
                or final.setup_interlock_protocol != proof.setup_interlock_protocol
            ):
                self.failed.emit(
                    "The signed update changed before the full installer could "
                    "start, so it was not started."
                )
                return

            if not self._settled():
                self.failed.emit(
                    "Another update started before the full installer could run, "
                    "so it was not started."
                )
                return
            if self.isInterruptionRequested():
                return
            self.ready.emit(
                {
                    "release": release,
                    "installer": str(path),
                    "digest": digest,
                    "proof": final.as_interlock(),
                    "generation": self.generation,
                }
            )
        except UpdateError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - never strand a half state
            self.failed.emit(str(exc))

    def _progress(self, done: int, total: int) -> None:
        if self.isInterruptionRequested():
            raise UpdateError("Download cancelled.")
        self.progress.emit(done, total)


class PendingVerifyWorker(QThread):
    """Read the cached pending update once, then verify it off the GUI thread.

    ``load_pending_update(require_verification=False)`` hashes the installer
    (often hundreds of megabytes), so it must never run on the GUI thread:
    this worker performs the single local read for a startup pass and follows
    it with one independent verification. Source/portable copies stop after
    the local read and never touch the network.

    Verification only ever produces a prompt. It never installs: the user must
    click **Restart and install**, on this launch or any other.
    """

    finished_with = Signal(object)

    def __init__(self, *, generation: int, token: int) -> None:
        super().__init__()
        self.generation = generation
        self.token = token

    def _payload(self, kind: str, **extra) -> dict:
        payload: dict[str, object] = {
            "kind": kind,
            "generation": self.generation,
            "token": self.token,
            "release": None,
            "installer": None,
            "digest": "",
            "manual_allowed": False,
            "reason": "",
            "message": "",
        }
        payload.update(extra)
        return payload

    def run(self) -> None:
        # One local, offline read per run. A missing or unreadable record is a
        # harmless "nothing to do" state, not an error banner.
        try:
            pending = load_pending_update(require_verification=False)
        except Exception:
            pending = None
        if self.isInterruptionRequested():
            return
        if pending is None:
            self.finished_with.emit(self._payload("none"))
            return
        release, installer = pending
        if not is_installed_build():
            # Offline-only: this copy cannot replace itself. Emit the local
            # metadata so the GUI can offer the release page, never a launch.
            self.finished_with.emit(self._payload("portable", release=release))
            return
        try:
            trusted, canonical = verify_pending_update((release, installer))
            status = pending_update_status(trusted, canonical)
            # Read the digest verification just registered in-process for these
            # exact bytes. Never fall back to the mutable state file: an absent
            # record means the bytes cannot be shown as trusted, so fail closed.
            digest = verified_installer_digest(canonical) or ""
        except UpdateNotVerified as exc:
            # Transient (offline, rate limit, GitHub hiccup): keep the cached
            # download so the user can retry verification.
            self.finished_with.emit(
                self._payload(
                    "transient",
                    release=release,
                    message=str(exc) or "Could not re-check the pending update.",
                )
            )
            return
        except UpdateError as exc:
            # Definitive: the cached bytes no longer match the published
            # checksum, or the release no longer offers this installer.
            self.finished_with.emit(
                self._payload(
                    "definitive",
                    release=release,
                    message=str(exc) or "The cached update could not be verified.",
                )
            )
            return
        except Exception as exc:  # pragma: no cover - defensive
            self.finished_with.emit(
                self._payload(
                    "transient",
                    release=release,
                    message=str(exc) or "Could not re-check the pending update.",
                )
            )
            return
        if self.isInterruptionRequested():
            return
        if not digest:
            # Verification registered no trusted digest for these bytes, so the
            # installer must not be exposed as launchable. Fail closed instead
            # of offering a prompt whose click could only fail.
            self.finished_with.emit(
                self._payload(
                    "definitive",
                    release=trusted,
                    message=(
                        "The cached update could not be confirmed for this "
                        "session. Download it again or open the release page."
                    ),
                )
            )
            return
        # Emit the canonical trusted tuple and the one status computed here.
        # The digest was registered by verification for exactly these bytes, so
        # the GUI never re-derives trust on its thread. Installation still needs
        # an explicit click.
        self.finished_with.emit(
            self._payload(
                "verified",
                release=trusted,
                installer=canonical,
                digest=digest,
                manual_allowed=bool(status.manual_allowed),
                reason=str(status.reason or ""),
            )
        )


class OllamaPullWorker(QThread):
    line = Signal(str)
    done = Signal(bool, str)

    def __init__(self, model: str) -> None:
        super().__init__()
        self.model = model
        self._cancel = threading.Event()
        self._response: object | None = None

    def cancel(self) -> None:
        self._cancel.set()
        response = self._response
        if response is not None:
            try:
                response.close()
            except Exception:
                pass

    def run(self) -> None:
        payload = json.dumps(
            {"model": self.model, "stream": True}
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{OLLAMA_URL}/api/pull",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            self._response = urllib.request.urlopen(request, timeout=1800)
            with self._response as response:
                for raw in response:
                    if self._cancel.is_set():
                        self.done.emit(False, "Model download cancelled.")
                        return
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    status = str(event.get("status") or "pulling").strip()
                    try:
                        total = int(event.get("total") or 0)
                        completed = int(event.get("completed") or 0)
                    except (TypeError, ValueError):
                        total = completed = 0
                    if total > 0:
                        percent = max(0, min(100, completed * 100 // total))
                        self.line.emit(
                            f"{status} {percent}% "
                            f"({completed / 1e6:.0f}/{total / 1e6:.0f} MB)"
                        )
                    else:
                        self.line.emit(status)
        except Exception as exc:
            if self._cancel.is_set():
                self.done.emit(False, "Model download cancelled.")
            else:
                self.done.emit(False, f"Model download failed: {exc}")
            return
        finally:
            self._response = None
        self.done.emit(True, f"{self.model} is ready.")


class LlamaInstallWorker(QThread):
    """Download the managed runtime and one explicitly selected model."""

    # A model file can exceed 7 GB, well beyond a signed 32-bit byte count.
    progress = Signal("qlonglong", "qlonglong")
    status = Signal(str)
    done = Signal(bool, str)

    def __init__(self, spec: ModelSpec, *, for_ears: bool = False) -> None:
        super().__init__()
        self.spec = spec
        self.for_ears = for_ears
        self._cancel = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self) -> None:
        self._cancel.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            if not runtime_ready():
                self.status.emit("Installing the local AI runtime...")
                install_runtime(
                    progress=self._progress,
                    cancelled=self._cancel.is_set,
                )
            if self._cancel.is_set():
                self.done.emit(False, "Model download cancelled.")
                return
            if not model_ready(self.spec):
                self.status.emit(f"Downloading {self.spec.name}...")
                install_model(
                    self.spec,
                    progress=self._progress,
                    cancelled=self._cancel.is_set,
                )
        except Exception as exc:
            if self._cancel.is_set():
                self.done.emit(False, "Model download cancelled.")
            else:
                self.done.emit(False, f"Model setup failed: {exc}")
            return
        self.done.emit(True, f"{self.spec.name} is ready.")

    def _progress(self, done: int, total: int) -> None:
        if self._cancel.is_set():
            raise RuntimeError("cancelled")
        self.progress.emit(int(done), int(total))


class ClickablePreview(QLabel):
    clicked = Signal()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


def _window_icon(kind: str) -> QIcon:
    icon = QIcon()
    for size in (16, 32):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        scale = size / 16.0
        pen = QPen(QColor(COLORS.text))
        pen.setWidthF(max(1.0, 1.15 * scale))
        pen.setCapStyle(Qt.FlatCap)
        pen.setJoinStyle(Qt.MiterJoin)
        painter.setPen(pen)
        if kind == "min":
            painter.drawLine(
                QPointF(3 * scale, 8 * scale), QPointF(13 * scale, 8 * scale)
            )
        elif kind == "max":
            painter.drawRect(QRectF(3.5 * scale, 3.5 * scale, 9 * scale, 9 * scale))
        elif kind == "restore":
            painter.drawRect(QRectF(3.5 * scale, 5.5 * scale, 8 * scale, 8 * scale))
            painter.drawLine(
                QPointF(5.5 * scale, 3.5 * scale), QPointF(12.5 * scale, 3.5 * scale)
            )
            painter.drawLine(
                QPointF(12.5 * scale, 3.5 * scale), QPointF(12.5 * scale, 10.5 * scale)
            )
        elif kind == "close":
            painter.drawLine(
                QPointF(4 * scale, 4 * scale), QPointF(12 * scale, 12 * scale)
            )
            painter.drawLine(
                QPointF(12 * scale, 4 * scale), QPointF(4 * scale, 12 * scale)
            )
        painter.end()
        icon.addPixmap(pixmap)
    return icon


class InlineClipPreview(QFrame):
    """Inline video player for the selected highlight."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PreviewPanel")
        # Height is owned by the table/detail splitter, not a fixed cap.
        self.setMinimumHeight(COMPACT_PREVIEW_MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._video_path = ""
        self._start_ms = 0
        self._end_ms = 0
        self._loaded = False
        self._seeked = False
        self._pending_seek = False
        self._want_play = False
        self._at_end = False
        self._dragging = False
        self._poster_source = QPixmap()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)

        self.stack = QStackedWidget()
        self.poster = ClickablePreview()
        self.poster.setObjectName("Preview")
        self.poster.setTextFormat(Qt.RichText)
        self.poster.setAlignment(Qt.AlignCenter)
        self.poster.setCursor(Qt.PointingHandCursor)
        self.poster.setToolTip("Select a highlight, then click Play")
        self.poster.setAccessibleName("Selected clip poster")
        self.poster.clicked.connect(self.toggle_play)
        self.poster.setText(self._empty_html())
        self.video = QVideoWidget()
        self.video.setMinimumHeight(140)
        self.stack.addWidget(self.poster)
        self.stack.addWidget(self.video)
        layout.addWidget(self.stack, 1)

        controls = QHBoxLayout()
        controls.setContentsMargins(SPACE.sm, SPACE.xs, SPACE.sm, SPACE.sm)
        controls.setSpacing(SPACE.sm)
        self.play_btn = QPushButton("Play")
        self.play_btn.setObjectName("TransportButton")
        self.play_btn.setMinimumWidth(
            _control_width(self.play_btn, "Pause")
        )
        self.play_btn.setToolTip("Play or pause the selected clip")
        self.play_btn.setAccessibleName("Play or pause the selected clip")
        self.play_btn.setEnabled(False)
        self.play_btn.clicked.connect(self.toggle_play)
        controls.addWidget(self.play_btn)
        self.back_btn = QPushButton("-5s")
        self.back_btn.setObjectName("TransportButton")
        self.back_btn.setMinimumWidth(_control_width(self.back_btn))
        self.back_btn.setToolTip("Jump back five seconds")
        self.back_btn.setAccessibleName("Jump back five seconds")
        self.back_btn.setEnabled(False)
        self.back_btn.clicked.connect(lambda: self.seek_relative(-5000))
        controls.addWidget(self.back_btn)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 1)
        self.slider.setEnabled(False)
        self.slider.setAccessibleName("Seek within the selected clip")
        self.slider.setToolTip("Seek within the selected clip")
        self.slider.sliderPressed.connect(self._slider_pressed)
        self.slider.sliderReleased.connect(self._slider_released)
        self.slider.sliderMoved.connect(self._slider_moved)
        controls.addWidget(self.slider, 1)
        self.ahead_btn = QPushButton("+5s")
        self.ahead_btn.setObjectName("TransportButton")
        self.ahead_btn.setMinimumWidth(_control_width(self.ahead_btn))
        self.ahead_btn.setToolTip("Jump forward five seconds")
        self.ahead_btn.setAccessibleName("Jump forward five seconds")
        self.ahead_btn.setEnabled(False)
        self.ahead_btn.clicked.connect(lambda: self.seek_relative(5000))
        controls.addWidget(self.ahead_btn)
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setObjectName("PreviewTime")
        self.time_label.setMinimumWidth(84)
        self.time_label.setAlignment(Qt.AlignCenter)
        controls.addWidget(self.time_label)
        self.open_btn = QPushButton("Open")
        self.open_btn.setObjectName("TransportButton")
        self.open_btn.setMinimumWidth(_control_width(self.open_btn))
        self.open_btn.setToolTip("Open the source video in the default player")
        self.open_btn.setAccessibleName("Open the source video")
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self._video_path))
        )
        controls.addWidget(self.open_btn)
        layout.addLayout(controls)

        self.error_label = QLabel("")
        # Shown only for a real playback failure (hidden on load and clear), so
        # it carries the danger role rather than the muted caption ink.
        self.error_label.setObjectName("Error")
        self.error_label.setWordWrap(True)
        self.error_label.setAccessibleName("Preview error")
        self.error_label.hide()
        layout.addWidget(self.error_label)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.85)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.positionChanged.connect(self._position_changed)
        self.player.playbackStateChanged.connect(self._state_changed)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.errorOccurred.connect(self._player_error)

    @staticmethod
    def _empty_html() -> str:
        heading = (
            f"font-size:{TYPE.dialog_body}px; font-weight:600; "
            f"color:{COLORS.secondary};"
        )
        body = (
            f"font-size:{TYPE.caption}px; color:{COLORS.placeholder}; "
            "margin-top:5px;"
        )
        return (
            "<div style='text-align:center;'>"
            f"<div style='{heading}'>No clip selected</div>"
            f"<div style='{body}'>Choose a highlight above to preview it.</div>"
            "</div>"
        )

    @staticmethod
    def _ready_html() -> str:
        heading = (
            f"font-size:{TYPE.dialog_body}px; font-weight:600; "
            f"color:{COLORS.secondary};"
        )
        body = (
            f"font-size:{TYPE.caption}px; color:{COLORS.placeholder}; "
            "margin-top:5px;"
        )
        return (
            "<div style='text-align:center;'>"
            f"<div style='{heading}'>Ready to preview</div>"
            f"<div style='{body}'>Click Play to watch this clip.</div>"
            "</div>"
        )

    def _set_transport_enabled(self, enabled: bool) -> None:
        """Transport carries no action until a clip is loaded."""

        for widget in (self.play_btn, self.back_btn, self.ahead_btn, self.slider):
            widget.setEnabled(enabled)

    def load(
        self,
        video_path: str,
        start: float,
        end: float,
        poster_path: str | None = None,
    ) -> None:
        self.player.stop()
        self._video_path = video_path
        self._start_ms = max(0, int(start * 1000))
        self._end_ms = max(self._start_ms + 250, int(end * 1000))
        self._loaded = True
        self._seeked = False
        self._pending_seek = True
        self._want_play = False
        self._at_end = False
        self._dragging = False
        self.error_label.hide()
        self.error_label.setText("")

        self._poster_source = QPixmap(poster_path) if poster_path else QPixmap()
        self.stack.setCurrentWidget(self.poster)
        if self._poster_source.isNull():
            self.poster.clear()
            self.poster.setText(self._ready_html())
        else:
            self.poster.setText("")
            self._scale_poster()

        duration = self._end_ms - self._start_ms
        self.slider.setRange(0, max(1, duration))
        self.slider.setValue(0)
        self._set_transport_enabled(True)
        self.open_btn.setEnabled(True)
        self.time_label.setText(f"0:00 / {self._mmss(duration)}")
        self.player.setSource(QUrl.fromLocalFile(str(Path(video_path))))

    def clear(self) -> None:
        self._loaded = False
        self._seeked = False
        self._pending_seek = False
        self._want_play = False
        self._at_end = False
        self._dragging = False
        self._video_path = ""
        self._poster_source = QPixmap()
        self.player.stop()
        self.player.setSource(QUrl())
        self.stack.setCurrentWidget(self.poster)
        self.poster.clear()
        self.poster.setText(self._empty_html())
        self.error_label.hide()
        self.error_label.setText("")
        self.slider.setRange(0, 1)
        self.slider.setValue(0)
        self._set_transport_enabled(False)
        self.play_btn.setText("Play")
        self.open_btn.setEnabled(False)
        self.time_label.setText("0:00 / 0:00")

    def release_media(self) -> None:
        self.clear()

    def toggle_play(self) -> None:
        if not self._loaded:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._want_play = False
            self.player.pause()
            return
        if (
            self._at_end
            or not self._seeked
            or self.player.position() < self._start_ms
            or self.player.position() >= self._end_ms
        ):
            self._at_end = False
            self.player.setPosition(self._start_ms)
        self._want_play = True
        self.stack.setCurrentWidget(self.video)
        self.player.play()

    def seek_relative(self, delta_ms: int) -> None:
        if not self._loaded:
            return
        position = self.player.position() + delta_ms
        position = max(self._start_ms, min(self._end_ms - 100, position))
        self._at_end = False
        self.player.setPosition(position)

    def _slider_pressed(self) -> None:
        self._dragging = True

    def _slider_released(self) -> None:
        self._dragging = False
        self._at_end = False
        self.player.setPosition(self._start_ms + self.slider.value())

    def _slider_moved(self, value: int) -> None:
        self._at_end = False
        self.player.setPosition(self._start_ms + value)

    def _media_status(self, status) -> None:
        if status in {
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        } and self._pending_seek:
            self._pending_seek = False
            self.player.setPosition(self._start_ms)
            self._seeked = True
            if self._want_play:
                self.player.play()
            else:
                self.player.pause()
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._player_error(None, "This video codec cannot be previewed here.")

    def _player_error(self, error, message: str) -> None:
        self.error_label.setText(
            f"Preview unavailable: {message or 'codec not supported'}. "
            "Use Open to play the source file."
        )
        self.error_label.show()
        self.stack.setCurrentWidget(self.poster)

    def _position_changed(self, position: int) -> None:
        if not self._seeked:
            return
        duration = self._end_ms - self._start_ms
        if not self._dragging:
            self.slider.setValue(max(0, min(duration, position - self._start_ms)))
        self.time_label.setText(
            f"{self._mmss(max(0, position - self._start_ms))} / {self._mmss(duration)}"
        )
        if position >= self._end_ms - 80 and not self._at_end:
            self._at_end = True
            self._want_play = False
            self.player.pause()

    def _state_changed(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setText("Pause" if playing else "Play")
        if playing:
            self.stack.setCurrentWidget(self.video)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._scale_poster()

    def _scale_poster(self) -> None:
        if self._poster_source.isNull() or self.stack.currentWidget() is not self.poster:
            return
        size = self.poster.size()
        if size.width() < 8 or size.height() < 8:
            return
        self.poster.setPixmap(
            self._poster_source.scaled(
                size.width() - 12,
                size.height() - 12,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        )

    @staticmethod
    def _mmss(ms: int) -> str:
        seconds = max(0, int(ms / 1000))
        return f"{seconds // 60}:{seconds % 60:02d}"


class DetailSplitter(QSplitter):
    """Vertical table/viewer splitter that reports its own final size.

    The window resize event can run before Qt finishes laying out the results
    column, so a balance computed there sees a stale height. This signal fires
    with the real splitter geometry, which keeps the preview target honest at
    every window size without a timer guess.
    """

    resized = Signal()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.resized.emit()


class DropZone(QFrame):
    """Footage drop target. A mouse click, Return, or Space all browse."""

    pathDropped = Signal(str)
    clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("DropZone")
        self.setAccessibleName("Drop a video, or press Return to browse")
        self.setToolTip("Drop a video here, or press Return to choose one.")
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(68)
        self.setCursor(Qt.PointingHandCursor)
        self._drag_active = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACE.md, SPACE.sm, SPACE.md, SPACE.sm)
        layout.setSpacing(SPACE.hair)
        title = QLabel("Drop a video here")
        title.setObjectName("DropZoneTitle")
        title.setAlignment(Qt.AlignCenter)
        title.setAttribute(Qt.WA_TransparentForMouseEvents)
        subtitle = QLabel("or press Return to choose a video file")
        subtitle.setAlignment(Qt.AlignCenter)
        subtitle.setObjectName("Muted")
        subtitle.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(title)
        layout.addWidget(subtitle)

    def _browse(self) -> None:
        self.clicked.emit()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.setFocus(Qt.MouseFocusReason)
            self._browse()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._browse()
            event.accept()
            return
        super().keyPressEvent(event)

    def _set_drag_active(self, active: bool) -> None:
        if self.property("dragActive") == active:
            return
        self.setProperty("dragActive", active)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            self._set_drag_active(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._set_drag_active(False)
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self.pathDropped.emit(url.toLocalFile())
                event.acceptProposedAction()
                return


def load_app_fonts() -> None:
    global _FONTS_LOADED
    if _FONTS_LOADED:
        return
    font_dir = ASSET_DIR / "fonts"
    if not font_dir.is_dir():
        return
    for path in sorted(font_dir.glob("*.ttf")):
        QFontDatabase.addApplicationFont(str(path))
    _FONTS_LOADED = True


_FONTS_LOADED = False


def _wrap_tooltip(text: str, width: int = 62) -> str:
    """Wrap long tooltips so they do not stretch across the desktop."""

    lines: list[str] = []
    for line in str(text).splitlines():
        if len(line) <= width:
            lines.append(line)
            continue
        lines.extend(
            textwrap.wrap(
                line,
                width=width,
                break_long_words=False,
                break_on_hyphens=False,
            )
        )
    return "\n".join(lines)


def _control_width(button: QAbstractButton, longest: str = "") -> int:
    """Width that fits the longest label plus the real button padding.

    Fixed pixel widths clipped labels once the shared theme moved the control
    padding; computing from the painted font keeps them honest at any DPI.
    """

    label = longest or button.text()
    metrics = button.fontMetrics()
    return (
        max(metrics.horizontalAdvance(label), metrics.horizontalAdvance(button.text()))
        + 2 * SIZE.control_pad_x
        + 2 * SIZE.border
    )


def _clock(seconds: float) -> str:
    total = max(0, int(round(float(seconds))))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


_PREVIEW_SLOT = re.compile(r"_clip(\d+)_")
_PREVIEW_SOURCE_TAG = re.compile(r"_([0-9a-f]{10})_clip\d+_")


def _preview_source_tag(path: str) -> str:
    try:
        text = str(Path(path).expanduser().resolve())
    except (OSError, RuntimeError):
        text = str(path)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def _preview_for_clip(analysis: FileAnalysis, index: int) -> str:
    """Resolve the poster frame that belongs to ``analysis.clips[index]``.

    The pipeline writes one preview per clip in order, using an empty string
    when that slot's JPEG could not be rendered. Libraries saved by older
    builds omitted failed slots from the list entirely, so a positional lookup
    would shift every later poster onto the wrong clip. Those lists are matched
    by the deterministic ``_clipNN_`` token in the filename, and a mismatched
    source or slot yields no poster rather than a wrong one.
    """

    clips = getattr(analysis, "clips", None) or []
    if index < 0 or index >= len(clips):
        return ""
    previews = [
        str(item or "")
        for item in (getattr(analysis, "previews", None) or [])
    ]
    if not previews:
        return ""
    wanted = index + 1  # pipeline numbers thumbnails from one
    expected_source = _preview_source_tag(str(getattr(analysis, "path", "") or ""))

    def usable(candidate: str) -> bool:
        if not candidate:
            return False
        name = Path(candidate).name
        tag_match = _PREVIEW_SOURCE_TAG.search(name)
        if tag_match is not None and tag_match.group(1).lower() != expected_source:
            return False
        return Path(candidate).is_file()

    if len(previews) == len(clips):
        candidate = previews[index]
        if not candidate:
            return ""
        slot_match = _PREVIEW_SLOT.search(Path(candidate).name)
        if slot_match is not None and int(slot_match.group(1)) != wanted:
            return ""
        return candidate if usable(candidate) else ""

    # Legacy list: failed slots were omitted, so trust the clip number in the
    # deterministic filename instead of shifting by list position.
    for candidate in previews:
        if not candidate:
            continue
        slot_match = _PREVIEW_SLOT.search(Path(candidate).name)
        if slot_match is not None and int(slot_match.group(1)) == wanted:
            return candidate if usable(candidate) else ""
    return ""


def _ollama_loaded_models(timeout: float = 2.0) -> list[str] | None:
    """Names Ollama reports as resident, or ``None`` when it cannot answer."""

    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/ps", headers={"Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except Exception:
        return None
    items = payload.get("models") if isinstance(payload, dict) else None
    names: list[str] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("model") or "").strip()
        if name:
            names.append(name)
    return names


def _ollama_same_model(left: str, right: str) -> bool:
    left_text = str(left or "").strip().lower()
    right_text = str(right or "").strip().lower()
    if not left_text or not right_text:
        return False
    if left_text == right_text:
        return True
    left_base, _, left_tag = left_text.partition(":")
    right_base, _, right_tag = right_text.partition(":")
    return left_base == right_base and (
        not left_tag or not right_tag or left_tag == right_tag
    )


def _owns_bundled_runtime() -> bool:
    """True when this process has a bundled llama.cpp server of its own alive."""

    from .detect.ai import runtime_active

    return any(runtime_active(spec.id) for spec in MODELS)


def _release_ai_backend(model: str, still_idle: Callable[[], bool] | None = None) -> None:
    """Release Clipper's own AI backend when a game starts.

    Chooses by what is actually resident, not by the current UI selection: any
    active bundled llama.cpp server is stopped, and only the Ollama model(s)
    Clipper itself was using are unloaded. Unrelated models another app keeps
    loaded are never evicted, and an external OpenAI-compatible server is left
    alone because Clipper does not own it.

    ``still_idle`` is re-checked immediately before the destructive step so a
    scan the user started after the game signal is never cut off mid-flight.
    """

    model = str(model or "").strip()
    if _owns_bundled_runtime():
        if still_idle is not None and not still_idle():
            return
        # The bundled runtime is ours. Stop it whatever the selector now says,
        # so a previous bundled model (or the audio ears model) cannot keep VRAM.
        stop_runtime()
        return
    if not model or model.startswith(SERVER_PREFIX):
        # Nothing owned and resident, or a server Clipper does not control.
        return
    if any(item.id == model for item in MODELS):
        # A bundled GGUF that is not resident: no Ollama daemon owns that name,
        # so never ask it to unload a lookalike.
        return
    loaded = _ollama_loaded_models()
    if loaded is None:
        # No /api/ps answer: unload only the model the user selected.
        if still_idle is None or still_idle():
            unload_model(model, timeout=2.0)
        return
    for name in loaded:
        if _ollama_same_model(name, model):
            if still_idle is None or still_idle():
                unload_model(name, timeout=2.0)
            return


class HelpLabel(QLabel):
    """Small ? marker with a deliberate hover delay and generous hide grace."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__("?", parent)
        self.setObjectName("Help")
        self.setAlignment(Qt.AlignCenter)
        self.setFixedSize(SIZE.help, SIZE.help)
        self.setCursor(Qt.WhatsThisCursor)
        # Icon-only control: a screen reader needs the explanation, and the
        # first sentence is a useful short name.
        self.setAccessibleName(_wrap_tooltip(text).splitlines()[0])
        self.setAccessibleDescription(text)
        self._tooltip_text = text
        self._show_timer = QTimer(self)
        self._show_timer.setSingleShot(True)
        self._show_timer.setInterval(1000)
        self._show_timer.timeout.connect(self._really_show)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(500)
        self._hide_timer.timeout.connect(QToolTip.hideText)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hide_timer.stop()
        if not QToolTip.isVisible():
            self._show_timer.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._show_timer.stop()
        self._hide_timer.start()
        super().leaveEvent(event)

    def _really_show(self) -> None:
        if self.underMouse() and self._tooltip_text:
            QToolTip.showText(
                self.mapToGlobal(QPoint(0, self.height() + 4)),
                _wrap_tooltip(self._tooltip_text),
                self,
            )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        event.accept()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        event.accept()


class ToggleSwitch(QAbstractButton):
    """Lossless Scaling-style pill switch."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(SIZE.toggle_width, SIZE.toggle_height)
        self.setCursor(Qt.PointingHandCursor)
        self._offset = 0.0
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._animate)

    def get_offset(self) -> float:
        return self._offset

    def set_offset(self, value: float) -> None:
        self._offset = float(value)
        self.update()

    offset = Property(float, get_offset, set_offset)

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(checked)
        self._offset = 1.0 if checked else 0.0
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(SIZE.toggle_width, SIZE.toggle_height)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        checked = self.isChecked()
        enabled = self.isEnabled()
        track = self.rect().adjusted(1, 3, -1, -3)
        if not enabled:
            painter.setPen(QColor(COLORS.line))
            painter.setBrush(QColor(COLORS.disabled_surface))
        else:
            # The unchecked track is a control boundary, so it needs the control
            # border role (3:1 on panel), not the tooltip border.
            painter.setPen(QColor(COLORS.accent if checked else COLORS.control_border))
            painter.setBrush(QColor(COLORS.accent if checked else COLORS.control_hover))
        painter.drawRoundedRect(track, track.height() / 2, track.height() / 2)
        if self.hasFocus():
            pen = QPen(QColor(COLORS.focus))
            pen.setWidth(SIZE.border_focus)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(
                track.adjusted(-2, -2, 2, 2),
                track.height() / 2 + 2,
                track.height() / 2 + 2,
            )
        diameter = track.height() - 6
        x = track.left() + 3 + self._offset * (track.width() - diameter - 6)
        y = track.top() + 3
        painter.setPen(Qt.NoPen)
        if not enabled:
            painter.setBrush(QColor(COLORS.disabled))
        else:
            painter.setBrush(QColor(COLORS.on_accent if checked else COLORS.handle))
        painter.drawEllipse(int(x), int(y), diameter, diameter)
        painter.end()


class ToggleRow(QWidget):
    """Label + pill switch, with optional On/Off text."""

    toggled = Signal(bool)

    def __init__(
        self,
        title: str,
        checked: bool = False,
        parent: QWidget | None = None,
        show_state: bool = True,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE.sm)
        self.label = QLabel(title)
        self.label.setObjectName("ToggleLabel")
        self.switch = ToggleSwitch()
        self.switch.setAccessibleName(title)
        self.switch.setChecked(checked)
        self.state_label: QLabel | None = None
        layout.addWidget(self.label)
        layout.addStretch(1)
        layout.addWidget(self.switch)
        if show_state:
            self.state_label = QLabel("On" if checked else "Off")
            self.state_label.setObjectName("ToggleState")
            layout.addWidget(self.state_label)
        self.switch.toggled.connect(self._on_toggled)

    def setAccessibleName(self, name: str) -> None:  # noqa: N802
        super().setAccessibleName(name)
        self.switch.setAccessibleName(name)
        if self.state_label is not None:
            self.switch.setAccessibleDescription(
                "On" if self.switch.isChecked() else "Off"
            )

    def _on_toggled(self, checked: bool) -> None:
        if self.state_label is not None:
            self.state_label.setText("On" if checked else "Off")
        self.switch.setAccessibleDescription("On" if checked else "Off")
        self.toggled.emit(checked)

    def isChecked(self) -> bool:  # noqa: N802
        return self.switch.isChecked()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        self.switch.setChecked(checked)
        if self.state_label is not None:
            self.state_label.setText("On" if checked else "Off")

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        super().setEnabled(enabled)
        self.label.setEnabled(enabled)
        self.switch.setEnabled(enabled)
        if self.state_label is not None:
            self.state_label.setEnabled(enabled)

    def setToolTip(self, text: str) -> None:  # noqa: N802
        super().setToolTip(text)
        self.label.setToolTip(text)
        self.switch.setToolTip(text)
        if self.state_label is not None:
            self.state_label.setToolTip(text)


class AppDialog(QDialog):
    """Small in-app modal used instead of the platform QMessageBox.

    The shell stays frameless and draggable because the app owns its window
    chrome. The title is sentence case at the section step, and the body plus
    optional detail sit in selectable plain text wells that scroll instead of
    clipping. Escape closes, Enter confirms, and the safe action takes the
    initial focus.
    """

    # The theme styles QTextBrowser as an inset field. Dialog copy is not an
    # input, so strip the background, border, and padding while keeping the
    # theme text and selection colors. Widget-scoped, never global.
    _WELL_QSS = (
        "QTextBrowser#DialogWell {"
        " background: transparent; border: 0; padding: 0;"
        f" color: {COLORS.text};"
        f" selection-background-color: {COLORS.accent};"
        f" selection-color: {COLORS.on_accent};"
        "}"
    )

    # Worst-case wrap width for a text well, in logical pixels: the narrowest
    # panel the dialog allows, minus the panel insets and the scroll content
    # margins. It is only the pre-show floor; showEvent refits each well from
    # the live viewport width.
    _VIEW_PAD = SPACE.xs
    _TEXT_WIDTH = SIZE.dialog_min_width - 2 * SPACE.edge - 2 * _VIEW_PAD

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        message: str,
        *,
        confirm: str | None = None,
        cancel: str = "Close",
        kind: str = "info",
        detail: str = "",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("AppDialog")
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.setWindowTitle(title)
        self._drag_pos = None
        self._text_wells: list[tuple[QTextBrowser, int]] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(SPACE.xs, SPACE.xs, SPACE.xs, SPACE.xs)
        panel = QFrame()
        panel.setObjectName("DialogPanel")
        panel.setMinimumWidth(SIZE.dialog_min_width)
        panel.setMaximumWidth(SIZE.dialog_max_width)
        outer.addWidget(panel)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(SPACE.edge, SPACE.md, SPACE.edge, SPACE.md)
        layout.setSpacing(SPACE.md)

        top = QHBoxLayout()
        top.setSpacing(SPACE.sm)
        heading = QLabel(title)
        heading.setObjectName("Section")
        heading.setTextFormat(Qt.PlainText)
        heading.setWordWrap(True)
        heading.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        top.addWidget(heading, 1)
        close = QPushButton()
        close.setObjectName("IconButton")
        close.setIcon(_window_icon("close"))
        close.setIconSize(QSize(SIZE.caption_icon, SIZE.caption_icon))
        close.setFixedSize(SIZE.control_min_height, SIZE.control_min_height)
        close.setAccessibleName("Close dialog")
        close.setToolTip("Close (Esc)")
        close.clicked.connect(self.reject)
        top.addWidget(close, 0, Qt.AlignTop)
        layout.addLayout(top)

        self.body = self._text_well(message, "Message", 6)
        layout.addWidget(self.body)

        self.detail = None
        if detail:
            self.detail = self._text_well(detail, "Details", 7)
            layout.addWidget(self.detail)

        actions = QHBoxLayout()
        actions.setSpacing(SPACE.sm)
        actions.addStretch(1)
        cancel_btn = QPushButton(cancel)
        cancel_btn.setAccessibleName(cancel)
        cancel_btn.clicked.connect(self.reject)
        actions.addWidget(cancel_btn)
        self.cancel_btn = cancel_btn
        self.confirm_btn = None
        if confirm:
            confirm_btn = QPushButton(confirm)
            confirm_btn.setObjectName("Accent")
            confirm_btn.setDefault(True)
            confirm_btn.setAutoDefault(True)
            confirm_btn.setAccessibleName(confirm)
            confirm_btn.clicked.connect(self.accept)
            actions.addWidget(confirm_btn)
            self.confirm_btn = confirm_btn
            # A focused autoDefault button becomes the effective default in Qt,
            # so cancel must not be one or focusing it would silently take Enter
            # away from confirm.
            cancel_btn.setAutoDefault(False)
        layout.addLayout(actions)
        # Safe focus: a stray Enter on a destructive prompt must not confirm it,
        # so the cancel action starts focused. The confirm action stays the
        # default button, exactly as before, so Enter from elsewhere still
        # confirms.
        cancel_btn.setFocus(Qt.OtherFocusReason)
        # Visual order is heading, close, body, detail, actions. Qt derives tab
        # order from creation order, so state the chain explicitly.
        chain: list[QWidget] = [close]
        chain.extend(view for view, _rows in self._text_wells)
        chain.append(cancel_btn)
        if self.confirm_btn is not None:
            chain.append(self.confirm_btn)
        for first, second in zip(chain, chain[1:]):
            QWidget.setTabOrder(first, second)

    def _text_well(self, text: str, accessible: str, max_rows: int) -> QTextBrowser:
        """Selectable plain text in a well that scrolls instead of clipping.

        ``setPlainText`` pins the content to plain text, so a Windows path or an
        FFmpeg log line is never reinterpreted as markup. A text browser wraps
        at any character, which keeps a long unbreakable path readable; a
        word-wrapped label clips it. ``_WELL_QSS`` strips the inset field look
        so this reads as dialog copy, not an input.

        Height is measured from the wrapped document at the live viewport width
        and capped in row units: one line of copy reserves one line, and a long
        detail scrolls in place.
        """

        view = QTextBrowser()
        view.setObjectName("DialogWell")
        view.setAccessibleName(accessible)
        view.setStyleSheet(self._WELL_QSS)
        view.setPlainText(text)
        view.setOpenLinks(False)
        view.setOpenExternalLinks(False)
        view.setTextInteractionFlags(
            Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard
        )
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        view.setFrameShape(QFrame.NoFrame)
        view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        view.setFixedHeight(self._measured_rows(view, text, max_rows))
        # A text view takes Return for itself; forward it so Enter still
        # confirms and Escape still closes with the cursor in the message.
        view.installEventFilter(self)
        self._text_wells.append((view, max_rows))
        return view

    def _measured_rows(self, view: QTextBrowser, text: str, max_rows: int) -> int:
        metrics = view.fontMetrics()
        needed = metrics.boundingRect(
            0, 0, self._TEXT_WIDTH, 20_000, Qt.TextWordWrap, text
        ).height()
        needed += 2 * self._VIEW_PAD
        return max(SIZE.row_height, min(int(needed + 0.5), SIZE.row_height * max_rows))

    def _fit_text(self) -> None:
        """Refit each well to its real wrapped height after the first layout.

        Setting the document width to the live viewport makes its height the
        true height of the copy at this width. Capping it keeps a long reason
        scrollable instead of stretching the dialog past the screen, and turning
        the scrollbar off when it fits keeps a short message from reserving an
        empty track.
        """

        for view, max_rows in self._text_wells:
            width = view.viewport().width()
            if width <= 0:
                continue
            document = view.document()
            document.setTextWidth(width)
            needed = int(document.size().height() + 0.5) + 2 * self._VIEW_PAD
            cap = SIZE.row_height * max_rows
            view.setFixedHeight(max(SIZE.row_height, min(needed, cap)))
            view.setVerticalScrollBarPolicy(
                Qt.ScrollBarAsNeeded if needed > cap else Qt.ScrollBarAlwaysOff
            )

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.adjustSize()
        self._fit_text()
        self.adjustSize()
        self._fit_to_screen()
        self._center_on_parent()

    def _fit_to_screen(self) -> None:
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        width = min(self.width(), available.width() - 2 * SPACE.sm)
        height = min(self.height(), available.height() - 2 * SPACE.sm)
        if width < self.width() or height < self.height():
            self.resize(max(width, 1), max(height, 1))

    def _center_on_parent(self) -> None:
        """Center on the parent, then keep the whole frame on screen.

        Centering alone puts a dialog partly off screen when the parent window
        sits near an edge, so the final position is clamped into the available
        rect after the size fit. With no parent, the screen center is used.
        """

        screen = self.screen() or QGuiApplication.primaryScreen()
        parent = self.parentWidget()
        if parent is not None:
            center = parent.window().frameGeometry().center()
        elif screen is not None:
            center = screen.availableGeometry().center()
        else:
            return
        x = center.x() - self.width() // 2
        y = center.y() - self.height() // 2
        if screen is not None:
            area = screen.availableGeometry()
            x = max(area.left(), min(x, area.right() - self.width() + 1))
            y = max(area.top(), min(y, area.bottom() - self.height() + 1))
        self.move(x, y)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def eventFilter(self, obj, event):  # noqa: N802
        # The body is a text view, so Escape would be swallowed there and never
        # reach the dialog. Route Escape and, when a confirm action exists,
        # Return, so the documented Escape and Enter contract does not depend on
        # where the cursor happens to be. Selection, copy, and scrolling stay
        # with the view.
        if (
            obj in {view for view, _rows in self._text_wells}
            and event.type() == QEvent.KeyPress
        ):
            key = event.key()
            if key == Qt.Key_Escape:
                self.reject()
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter) and self.confirm_btn is not None:
                self.confirm_btn.click()
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)


def show_message(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    kind: str = "info",
    detail: str = "",
) -> None:
    AppDialog(parent, title, message, kind=kind, detail=detail).exec()


def ask_confirm(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    confirm: str = "Continue",
    cancel: str = "Not now",
    kind: str = "info",
    detail: str = "",
) -> bool:
    dialog = AppDialog(
        parent,
        title,
        message,
        confirm=confirm,
        cancel=cancel,
        kind=kind,
        detail=detail,
    )
    return dialog.exec() == QDialog.Accepted


class ClipPreviewDialog(QDialog):
    """In-app playback of one detected clip before export.

    A sentence case caption wraps, transport buttons are sized from their real
    labels, and the video area shrinks with the window so the dialog fits the
    screen instead of pinning a fixed block.
    """

    def __init__(
        self,
        parent: QWidget | None,
        video_path: str,
        start: float,
        end: float,
        caption: str,
        reason: str = "",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("AppDialog")
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.setWindowTitle(f"Preview · {caption}")
        self.video_path = video_path
        self.start_ms = max(0, int(start * 1000))
        self.end_ms = max(self.start_ms + 250, int(end * 1000))
        self._at_end = False
        self._seeked = False
        self._dragging = False
        self._reason_view: QTextBrowser | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(SPACE.xs, SPACE.xs, SPACE.xs, SPACE.xs)
        panel = QFrame()
        panel.setObjectName("DialogPanel")
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(SPACE.md, SPACE.md, SPACE.md, SPACE.md)
        layout.setSpacing(SPACE.sm)

        top = QHBoxLayout()
        top.setSpacing(SPACE.sm)
        heading = QLabel("Preview")
        heading.setObjectName("Section")
        top.addWidget(heading)
        self.caption_label = QLabel(caption)
        self.caption_label.setObjectName("FieldLabel")
        self.caption_label.setTextFormat(Qt.PlainText)
        self.caption_label.setWordWrap(True)
        self.caption_label.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Preferred
        )
        top.addWidget(self.caption_label, 1)
        close = QPushButton()
        close.setObjectName("IconButton")
        close.setIcon(_window_icon("close"))
        close.setIconSize(QSize(SIZE.caption_icon, SIZE.caption_icon))
        close.setFixedSize(SIZE.control_min_height, SIZE.control_min_height)
        close.setAccessibleName("Close preview")
        close.setToolTip("Close (Esc)")
        close.clicked.connect(self.reject)
        top.addWidget(close, 0, Qt.AlignTop)
        layout.addLayout(top)

        self.video = QVideoWidget()
        # The clip is the point of this dialog, so the viewer takes the spare
        # space; the documented preview floor keeps it usable when the window
        # is short.
        self.video.setMinimumHeight(SUPPORTED_PREVIEW_MIN_HEIGHT)
        self.video.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.video.setAccessibleName("Clip preview")
        layout.addWidget(self.video, 1)

        self.error_label = QLabel("")
        self.error_label.setObjectName("Error")
        self.error_label.setTextFormat(Qt.PlainText)
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)

        controls = QHBoxLayout()
        controls.setSpacing(SPACE.sm)
        self.play_btn = QPushButton("Play")
        self.play_btn.setMinimumWidth(_control_width(self.play_btn, "Pause"))
        self.play_btn.setToolTip("Play or pause (Space)")
        self.play_btn.setAccessibleName("Play or pause the clip")
        self.play_btn.clicked.connect(self._toggle_play)
        controls.addWidget(self.play_btn)
        back_btn = QPushButton("Back 5s")
        back_btn.setMinimumWidth(_control_width(back_btn))
        back_btn.setToolTip("Jump back five seconds")
        back_btn.setAccessibleName("Jump back five seconds")
        back_btn.clicked.connect(lambda: self._seek_relative(-5000))
        controls.addWidget(back_btn)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, max(1, self.end_ms - self.start_ms))
        self.slider.setToolTip("Seek within the clip")
        self.slider.setAccessibleName("Seek within the clip")
        self.slider.sliderPressed.connect(self._slider_pressed)
        self.slider.sliderReleased.connect(self._slider_released)
        self.slider.sliderMoved.connect(self._slider_moved)
        controls.addWidget(self.slider, 1)
        ahead_btn = QPushButton("Forward 5s")
        ahead_btn.setMinimumWidth(_control_width(ahead_btn))
        ahead_btn.setToolTip("Jump forward five seconds")
        ahead_btn.setAccessibleName("Jump forward five seconds")
        ahead_btn.clicked.connect(lambda: self._seek_relative(5000))
        controls.addWidget(ahead_btn)
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setObjectName("PreviewTime")
        self.time_label.setMinimumWidth(96)
        controls.addWidget(self.time_label)
        open_btn = QPushButton("Open")
        open_btn.setToolTip("Open the source video in the default player")
        open_btn.setAccessibleName("Open the source video")
        open_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.video_path))
        )
        controls.addWidget(open_btn)
        layout.addLayout(controls)

        if reason:
            self._reason_view = self._reason_well(reason)
            layout.addWidget(self._reason_view)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.85)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.positionChanged.connect(self._position_changed)
        self.player.playbackStateChanged.connect(self._state_changed)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.errorOccurred.connect(self._player_error)
        self.player.setSource(QUrl.fromLocalFile(str(Path(video_path))))

        self.resize(1000, 680)
        self.play_btn.setFocus(Qt.OtherFocusReason)

    def _reason_well(self, reason: str) -> QTextBrowser:
        """Plain selectable reason text, fitted to its wrap and capped at 4 rows.

        Same text-well construction as ``AppDialog`` so the two read as one
        family, and so a long unbroken reason still wraps instead of clipping.
        The reason is the director's own words, selectable, never markup.
        """

        view = QTextBrowser()
        view.setObjectName("DialogWell")
        view.setAccessibleName("Why this clip")
        view.setStyleSheet(AppDialog._WELL_QSS)
        view.setPlainText(reason)
        view.setOpenLinks(False)
        view.setOpenExternalLinks(False)
        view.setTextInteractionFlags(
            Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard
        )
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        view.setFrameShape(QFrame.NoFrame)
        view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        view.setFixedHeight(SIZE.row_height * 2)
        return view

    def _fit_reason(self) -> None:
        if self._reason_view is None:
            return
        width = self._reason_view.viewport().width()
        if width <= 0:
            return
        document = self._reason_view.document()
        document.setTextWidth(width)
        needed = int(document.size().height() + 0.5) + 2 * SPACE.xs
        cap = SIZE.row_height * 4
        self._reason_view.setFixedHeight(max(SIZE.row_height, min(needed, cap)))
        self._reason_view.setVerticalScrollBarPolicy(
            Qt.ScrollBarAsNeeded if needed > cap else Qt.ScrollBarAlwaysOff
        )

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._fit_reason()
        self._fit_to_screen()
        self._center_on_parent()

    def _fit_to_screen(self) -> None:
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        width = min(self.width(), available.width() - 2 * SPACE.sm)
        height = min(self.height(), available.height() - 2 * SPACE.sm)
        if width < self.width() or height < self.height():
            self.resize(max(width, 1), max(height, 1))

    def _center_on_parent(self) -> None:
        """Center on the parent, then keep the whole frame on screen.

        Center-then-clamp, so a parent window near a screen edge cannot push the
        dialog partly off screen. With no parent, the screen center is used.
        """

        screen = self.screen() or QGuiApplication.primaryScreen()
        parent = self.parentWidget()
        if parent is not None:
            center = parent.window().frameGeometry().center()
        elif screen is not None:
            center = screen.availableGeometry().center()
        else:
            return
        x = center.x() - self.width() // 2
        y = center.y() - self.height() // 2
        if screen is not None:
            area = screen.availableGeometry()
            x = max(area.left(), min(x, area.right() - self.width() + 1))
            y = max(area.top(), min(y, area.bottom() - self.height() + 1))
        self.move(x, y)

    def _media_status(self, status) -> None:
        if status in {
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        } and not self._seeked:
            self._seeked = True
            self.player.setPosition(self.start_ms)
            self.player.play()
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._player_error(None, "This video codec cannot be previewed here.")

    def _player_error(self, error, message: str) -> None:
        self.error_label.setText(
            f"Preview unavailable: {message or 'codec not supported'}. "
            "Use Open to play the source file."
        )
        self.error_label.show()

    def _toggle_play(self) -> None:
        if self._at_end:
            self._at_end = False
            self.player.setPosition(self.start_ms)
            self.player.play()
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if self.player.position() < self.start_ms or self.player.position() >= self.end_ms:
                self.player.setPosition(self.start_ms)
            self.player.play()

    def _seek_relative(self, delta_ms: int) -> None:
        position = self.player.position() + delta_ms
        position = max(self.start_ms, min(self.end_ms - 100, position))
        self._at_end = False
        self.player.setPosition(position)

    def _slider_pressed(self) -> None:
        self._dragging = True

    def _slider_released(self) -> None:
        self._dragging = False
        self._at_end = False
        self.player.setPosition(self.start_ms + self.slider.value())

    def _slider_moved(self, value: int) -> None:
        self._at_end = False
        self.player.setPosition(self.start_ms + value)

    def _position_changed(self, position: int) -> None:
        if not self._seeked:
            return
        if not self._dragging:
            self.slider.setValue(max(0, min(self.end_ms - self.start_ms, position - self.start_ms)))
        self.time_label.setText(
            f"{self._mmss(max(0, position - self.start_ms))} / "
            f"{self._mmss(self.end_ms - self.start_ms)}"
        )
        if position >= self.end_ms - 80 and not self._at_end:
            self._at_end = True
            self.player.pause()

    def _state_changed(self, state) -> None:
        self.play_btn.setText(
            "Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "Play"
        )

    @staticmethod
    def _mmss(ms: int) -> str:
        seconds = max(0, int(ms / 1000))
        return f"{seconds // 60}:{seconds % 60:02d}"

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.reject()
            return
        if event.key() == Qt.Key_Space:
            self._toggle_play()
            return
        super().keyPressEvent(event)

    def reject(self) -> None:  # noqa: N802
        self._release_media()
        super().reject()

    def _release_media(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())

    def closeEvent(self, event) -> None:  # noqa: N802
        self._release_media()
        super().closeEvent(event)


class LibraryDialog(QDialog):
    """Reopen previous scans and manage saved history.

    Loaded, empty, and failed reads all render in one list style. A failed read
    reports in the status line, in error ink, with the reason also in full on
    the status tooltip. The selected scan and the scroll position survive a
    refresh, so a background save that lands while this dialog is open never
    moves the row under the cursor.
    """

    def __init__(self, parent: QWidget, library: ClipLibrary) -> None:
        super().__init__(parent)
        self.library = library
        self.selected_scan_id = ""
        self.deleted_ids: list[str] = []
        self.setWindowTitle("Clip library")
        self.resize(760, 480)
        self.setMinimumSize(560, 360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACE.edge, SPACE.md, SPACE.edge, SPACE.md)
        layout.setSpacing(SPACE.sm)
        title = QLabel("Clip library")
        title.setObjectName("Section")
        layout.addWidget(title)
        hint = QLabel(
            "Reopen a scan to keep its notes, tags, keep/reject decisions, "
            "and export history. Everything is stored locally."
        )
        hint.setObjectName("Muted")
        hint.setTextFormat(Qt.PlainText)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addSpacing(SPACE.xs)

        self.list = QListWidget()
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setAccessibleName("Saved scans")
        self.list.itemDoubleClicked.connect(lambda _: self._open())
        self.list.currentItemChanged.connect(self._update_actions)
        layout.addWidget(self.list, 1)

        self.status = QLabel("")
        self.status.setObjectName("Status")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        actions = QHBoxLayout()
        actions.setSpacing(SPACE.sm)
        delete = QPushButton("Delete")
        delete.setToolTip("Remove this scan from the library. Source footage is untouched.")
        delete.clicked.connect(self._delete)
        actions.addWidget(delete)
        refresh = QPushButton("Refresh")
        refresh.setObjectName("Mono")
        refresh.setToolTip("Reload scans saved by a background queue job.")
        refresh.clicked.connect(self.refresh)
        actions.addWidget(refresh)
        actions.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        open_btn = QPushButton("Open scan")
        open_btn.setObjectName("Accent")
        open_btn.setDefault(True)
        open_btn.setAutoDefault(True)
        open_btn.clicked.connect(self._open)
        actions.addWidget(open_btn)
        layout.addLayout(actions)
        self.delete_btn = delete
        self.open_btn = open_btn
        self.close_btn = close
        self.refresh()
        self.list.setFocus(Qt.OtherFocusReason)
        for first, second in zip(
            (self.list, delete, refresh, close, open_btn),
            (delete, refresh, close, open_btn),
        ):
            QWidget.setTabOrder(first, second)

    def refresh(self) -> None:
        selected = self._selected()
        scroll = self.list.verticalScrollBar().value()
        error_text = ""
        try:
            scans = self.library.scans()
        except LibraryError as exc:
            scans = []
            error_text = f"Library error: {exc}"
        self.list.clear()
        rows: dict[str, QListWidgetItem] = {}
        for info in scans:
            item = QListWidgetItem(info.label)
            item.setData(Qt.UserRole, info.id)
            item.setToolTip(
                _wrap_tooltip(
                    f"{info.input_path}\n"
                    f"Created {info.created_at}\n"
                    f"{info.clips} clip(s), {info.kept} kept"
                )
            )
            self.list.addItem(item)
            rows[info.id] = item
        if not scans:
            empty = QListWidgetItem(
                "No saved scans yet. Run a scan and it appears here."
            )
            empty.setFlags(Qt.NoItemFlags)
            empty.setForeground(QBrush(QColor(COLORS.placeholder)))
            self.list.addItem(empty)
        if scans:
            item = rows.get(selected) or self.list.item(0)
            if item is not None:
                self.list.setCurrentItem(item)
        self._update_actions()
        self._restore_scroll(self.list, scroll)
        self._set_status(scans, error_text)

    def _set_status(self, scans: list, error_text: str) -> None:
        if error_text:
            self._status_ink("Error")
            self.status.setText(error_text)
            self.status.setToolTip(_wrap_tooltip(error_text))
            return
        self._status_ink("Status")
        self.status.setToolTip("")
        if scans:
            kept = sum(int(getattr(info, "kept", 0) or 0) for info in scans)
            self.status.setText(
                f"{len(scans)} saved scan(s) · {kept} kept · newest first"
            )
        else:
            self.status.setText("No saved scans.")

    def _status_ink(self, name: str) -> None:
        if self.status.objectName() == name:
            return
        self.status.setObjectName(name)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    @staticmethod
    def _restore_scroll(view: QListWidget, value: int) -> None:
        """Reapply a scroll offset after Qt has laid the new rows out."""

        def apply() -> None:
            try:
                bar = view.verticalScrollBar()
                bar.setValue(max(bar.minimum(), min(value, bar.maximum())))
            except RuntimeError:
                pass

        QTimer.singleShot(0, apply)

    def _update_actions(self, *_args) -> None:
        # ``currentItemChanged`` can fire before the action buttons are wired if
        # the list is rebuilt during construction, so guard on their existence.
        if not hasattr(self, "open_btn"):
            return
        has_scan = bool(self._selected())
        self.open_btn.setEnabled(has_scan)
        self.delete_btn.setEnabled(has_scan)

    def _selected(self) -> str:
        item = self.list.currentItem()
        return str(item.data(Qt.UserRole) or "") if item is not None else ""

    def _open(self) -> None:
        scan_id = self._selected()
        if not scan_id:
            return
        self.selected_scan_id = scan_id
        self.accept()

    def _delete(self) -> None:
        scan_id = self._selected()
        item = self.list.currentItem()
        if not scan_id or item is None:
            return
        if not ask_confirm(
            self,
            "Delete saved scan?",
            item.text(),
            confirm="Delete",
            kind="warning",
        ):
            return
        try:
            self.library.delete(scan_id)
        except LibraryError as exc:
            show_message(self, "Library", str(exc), kind="critical")
            return
        self.deleted_ids.append(scan_id)
        if self.selected_scan_id == scan_id:
            self.selected_scan_id = ""
        self.refresh()


class WorkflowDialog(QDialog):
    """Watch folders, the background queue, and pause/idle controls.

    Empty, loaded, running, failed, and paused states share one row style: a
    single line that elides, with the full path and reason in the tooltip, so a
    long folder path or a long FFmpeg error never creates a horizontal
    scrollbar. The periodic refresh keeps the selection and both scroll offsets,
    so rows do not jump under the cursor every two seconds.
    """

    _STATUS_LABELS = {
        "queued": "Queued",
        "running": "Running",
        "done": "Done",
        "failed": "Failed",
        "cancelled": "Cancelled",
    }

    def __init__(self, main: "MainWindow", workflow: ScanWorkflow) -> None:
        super().__init__(main)
        self.main = main
        self.workflow = workflow
        self._loading = False
        self.setWindowTitle("Watch folders and scan queue")
        self.resize(820, 620)
        self.setMinimumSize(620, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACE.edge, SPACE.md, SPACE.edge, SPACE.md)
        layout.setSpacing(SPACE.sm)
        title = QLabel("Watch folders and scan queue")
        title.setObjectName("Section")
        layout.addWidget(title)
        hint = QLabel(
            "Clipper queues new recordings after they settle, then scans them "
            "when the PC is idle. Existing files are ignored when a folder is added."
        )
        hint.setObjectName("Muted")
        hint.setTextFormat(Qt.PlainText)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addSpacing(SPACE.xs)

        folder_header = QHBoxLayout()
        folder_header.setSpacing(SPACE.sm)
        folder_header.addWidget(self._label("Watch folders"))
        folder_header.addStretch(1)
        add = QPushButton("Add folder")
        add.setObjectName("Mono")
        add.clicked.connect(self._add_folder)
        folder_header.addWidget(add)
        add_current = QPushButton("Add current")
        add_current.setObjectName("Mono")
        add_current.setToolTip("Use the footage folder currently selected in the main window.")
        add_current.clicked.connect(self._add_current)
        folder_header.addWidget(add_current)
        subfolders = QPushButton("Subfolders")
        subfolders.setObjectName("Mono")
        subfolders.setToolTip("Include subfolders for the selected watch folder.")
        subfolders.clicked.connect(self._toggle_subfolders)
        folder_header.addWidget(subfolders)
        remove = QPushButton("Remove")
        remove.setObjectName("Mono")
        remove.clicked.connect(self._remove_folder)
        folder_header.addWidget(remove)
        layout.addLayout(folder_header)
        self.folders = QListWidget()
        self.folders.setTextElideMode(Qt.ElideRight)
        self.folders.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.folders.setAccessibleName("Watch folders")
        # A fixed cap keeps the folder list from crowding the queue below it;
        # 130 DIP shows about four rows.
        self.folders.setMaximumHeight(130)
        self.folders.itemChanged.connect(self._folder_changed)
        layout.addWidget(self.folders)

        options = QHBoxLayout()
        options.setSpacing(SPACE.md)
        self.pause = ToggleRow("Pause queue")
        self.pause.setToolTip("Stop starting new background scans. Active work finishes.")
        self.pause.toggled.connect(self._pause_changed)
        options.addWidget(self.pause)
        self.idle_only = ToggleRow("Only when idle")
        self.idle_only.setToolTip("Wait for two minutes without keyboard or mouse input.")
        self.idle_only.toggled.connect(self._idle_changed)
        options.addWidget(self.idle_only)
        options.addStretch(1)
        layout.addLayout(options)

        queue_header = QHBoxLayout()
        queue_header.setSpacing(SPACE.sm)
        queue_header.addWidget(self._label("Queue"))
        queue_header.addStretch(1)
        scan_now = QPushButton("Scan current now")
        scan_now.setObjectName("Mono")
        scan_now.clicked.connect(self._scan_current)
        queue_header.addWidget(scan_now)
        retry = QPushButton("Retry")
        retry.setObjectName("Mono")
        retry.clicked.connect(self._retry)
        queue_header.addWidget(retry)
        clear = QPushButton("Clear finished")
        clear.setObjectName("Mono")
        clear.clicked.connect(self._clear)
        queue_header.addWidget(clear)
        layout.addLayout(queue_header)
        self.jobs = QListWidget()
        self.jobs.setTextElideMode(Qt.ElideRight)
        self.jobs.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.jobs.setAccessibleName("Scan queue")
        layout.addWidget(self.jobs, 1)
        footer = QHBoxLayout()
        footer.setSpacing(SPACE.sm)
        self.status = QLabel("")
        self.status.setObjectName("Status")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        close = QPushButton("Close")
        # Escape closes the dialog; keeping Return inert keeps a stray key press
        # from starting a folder picker.
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        layout.addLayout(footer)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()
        self.folders.setFocus(Qt.OtherFocusReason)
        chain = [
            self.folders,
            add,
            add_current,
            subfolders,
            remove,
            self.pause,
            self.idle_only,
            self.jobs,
            scan_now,
            retry,
            clear,
            close,
        ]
        for first, second in zip(chain, chain[1:]):
            QWidget.setTabOrder(first, second)

    @staticmethod
    def _label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("Subhead")
        return label

    def _job_detail(self, job: QueueJob) -> str:
        detail = job.message or job.status
        if job.status == DONE and job.clips:
            detail = f"{job.clips} clip(s)"
            if job.scan_id:
                detail += " in Library"
        if job.error:
            detail = job.error
        eta = job.eta_label
        if eta:
            detail = f"{detail} · {eta}"
        # A stored message can hold newlines; one row stays one row.
        return " ".join(str(detail).split())

    def _job_text(self, job: QueueJob) -> str:
        label = self._STATUS_LABELS.get(job.status, str(job.status).title())
        stamp = job.created_at.replace("T", " ")[11:19] if job.created_at else ""
        detail = self._job_detail(job)
        parts = [label]
        if stamp:
            parts.append(stamp)
        parts.append(job.name)
        if detail:
            parts.append(detail)
        return " · ".join(parts)

    @staticmethod
    def _job_tooltip(job: QueueJob) -> str:
        """Full detail for the elided row: path, queue time, progress, reason."""

        created = job.created_at.replace("T", " ")[:19] if job.created_at else ""
        lines = [str(job.path)]
        if created:
            lines.append(f"Queued {created}")
        lines.append(f"Progress {int(job.progress * 100)}%")
        reason = job.error or job.message
        if reason:
            lines.append(str(reason))
        return _wrap_tooltip("\n".join(lines))

    @staticmethod
    def _job_ink(status: str) -> str:
        if status == FAILED:
            return COLORS.danger
        if status == RUNNING:
            return COLORS.text
        if status == DONE:
            return COLORS.success
        return COLORS.muted

    def refresh(self) -> None:
        if self._loading:
            return
        self._loading = True
        try:
            self.pause.blockSignals(True)
            self.idle_only.blockSignals(True)
            self.pause.setChecked(self.workflow.paused)
            self.idle_only.setChecked(self.workflow.idle_only)
            self.pause.blockSignals(False)
            self.idle_only.blockSignals(False)

            folder_scroll = self.folders.verticalScrollBar().value()
            selected = self.folders.currentItem()
            selected_path = (
                str(selected.data(Qt.UserRole) or "") if selected is not None else ""
            )
            self.folders.blockSignals(True)
            self.folders.clear()
            for folder in self.workflow.folders:
                text = folder.name + ("  (subfolders)" if folder.recursive else "")
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, folder.path)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if folder.enabled else Qt.Unchecked)
                scope = (
                    "Includes subfolders"
                    if folder.recursive
                    else "Top-level files only"
                )
                item.setToolTip(_wrap_tooltip(f"{folder.path}\n{scope}"))
                self.folders.addItem(item)
                if folder.path == selected_path:
                    self.folders.setCurrentItem(item)
            if self.folders.count() == 0:
                empty = QListWidgetItem("No watch folders yet.")
                empty.setFlags(Qt.NoItemFlags)
                empty.setForeground(QBrush(QColor(COLORS.placeholder)))
                self.folders.addItem(empty)
            self.folders.blockSignals(False)

            job_scroll = self.jobs.verticalScrollBar().value()
            selected_job = self.jobs.currentItem()
            selected_job_id = (
                str(selected_job.data(Qt.UserRole) or "")
                if selected_job is not None
                else ""
            )
            self.jobs.clear()
            active = 0
            for job in reversed(self.workflow.jobs[-80:]):
                if job.active:
                    active += 1
                item = QListWidgetItem(self._job_text(job))
                item.setData(Qt.UserRole, job.id)
                item.setToolTip(self._job_tooltip(job))
                item.setForeground(QBrush(QColor(self._job_ink(job.status))))
                self.jobs.addItem(item)
                if job.id == selected_job_id:
                    self.jobs.setCurrentItem(item)
            if self.jobs.count() == 0:
                empty = QListWidgetItem("Queue is empty.")
                empty.setFlags(Qt.NoItemFlags)
                empty.setForeground(QBrush(QColor(COLORS.placeholder)))
                self.jobs.addItem(empty)

            self._restore_scroll(self.folders, folder_scroll)
            self._restore_scroll(self.jobs, job_scroll)
            self._set_status(active)
        finally:
            self._loading = False

    @staticmethod
    def _restore_scroll(view: QListWidget, value: int) -> None:
        """Reapply a scroll offset after Qt has laid the new rows out."""

        def apply() -> None:
            try:
                bar = view.verticalScrollBar()
                bar.setValue(max(bar.minimum(), min(value, bar.maximum())))
            except RuntimeError:
                pass

        QTimer.singleShot(0, apply)

    def _set_status(self, active: int) -> None:
        # Paused changes what the counts mean, so it leads; a storage error is
        # the one state whose text has to read as a problem.
        prefix = "Queue paused · " if self.workflow.paused else ""
        text = (
            f"{prefix}{len(self.workflow.folders)} watch folder(s) · "
            f"{active} active · {self.workflow.pending_count()} waiting"
        )
        error = str(self.workflow.last_error or "")
        if error:
            text += f" · storage error: {error}"
        self._status_ink("Error" if error else "Status")
        self.status.setText(text)
        self.status.setToolTip(_wrap_tooltip(error) if error else "")

    def _status_ink(self, name: str) -> None:
        if self.status.objectName() == name:
            return
        self.status.setObjectName(name)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def _folder_changed(self, item: QListWidgetItem) -> None:
        if self._loading:
            return
        path = str(item.data(Qt.UserRole) or "")
        if not path:
            return
        self.workflow.set_folder_enabled(path, item.checkState() == Qt.Checked)
        self.refresh()

    def _add_folder(self) -> None:
        start = self.main.input_edit.text().strip()
        path = QFileDialog.getExistingDirectory(self, "Watch a folder", start)
        if not path:
            return
        try:
            self.workflow.add_folder(path, baseline=True)
        except (WorkflowError, OSError) as exc:
            show_message(self, "Watch folder", str(exc), kind="warning")
        self.refresh()

    def _add_current(self) -> None:
        target = self.main.input_edit.text().strip()
        if not target:
            show_message(self, "Watch folder", "Choose a footage folder first.")
            return
        path = Path(target)
        if path.is_file():
            path = path.parent
        try:
            self.workflow.add_folder(
                path,
                recursive=self.main.recursive.isChecked(),
                baseline=True,
            )
        except (WorkflowError, OSError) as exc:
            show_message(self, "Watch folder", str(exc), kind="warning")
        self.refresh()

    def _remove_folder(self) -> None:
        item = self.folders.currentItem()
        path = str(item.data(Qt.UserRole) or "") if item is not None else ""
        if path:
            self.workflow.remove_folder(path)
            self.refresh()

    def _toggle_subfolders(self) -> None:
        item = self.folders.currentItem()
        path = str(item.data(Qt.UserRole) or "") if item is not None else ""
        if not path:
            return
        for folder in self.workflow.folders:
            if folder.path == path:
                self.workflow.set_folder_recursive(path, not folder.recursive)
                break
        self.refresh()

    def _pause_changed(self, paused: bool) -> None:
        self.workflow.set_paused(paused)
        self.refresh()

    def _idle_changed(self, idle: bool) -> None:
        self.workflow.set_idle_only(idle)
        self.refresh()

    def _scan_current(self) -> None:
        target = self.main.input_edit.text().strip()
        if not target:
            show_message(self, "Scan queue", "Choose a footage folder or video first.")
            return
        try:
            job = self.workflow.enqueue_path(
                target,
                recursive=self.main.recursive.isChecked(),
            )
        except OSError as exc:
            show_message(self, "Scan queue", str(exc), kind="warning")
            return
        if job is None:
            self.status.setText("That path is already waiting in the queue.")
        else:
            self.status.setText(f"Queued {job.name}.")
        self.refresh()

    def _retry(self) -> None:
        item = self.jobs.currentItem()
        job_id = str(item.data(Qt.UserRole) or "") if item is not None else ""
        if job_id:
            self.workflow.retry(job_id)
            self.refresh()

    def _clear(self) -> None:
        self.workflow.clear_finished()
        self.refresh()

    def closeEvent(self, event) -> None:  # noqa: N802
        self.timer.stop()
        super().closeEvent(event)


class MainWindow(QMainWindow):
    def __init__(
        self, initial_input: str | None = None, *, diagnostic: bool = False
    ) -> None:
        super().__init__()
        self.setWindowTitle(f"Clipper {__version__}")
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self.resize(1280, 840)
        self.setMinimumSize(1120, 720)
        if VIDEO_ICON.is_file():
            self.setWindowIcon(QIcon(str(VIDEO_ICON)))

        self._diagnostic = bool(diagnostic)
        self._diagnostic_dir = (
            Path(tempfile.mkdtemp(prefix="clipper-diagnostic-"))
            if self._diagnostic
            else None
        )
        # Diagnostics (--smoke-test, --screenshot, --demo-shot) must never
        # recover, mutate, or persist real queue/library/update/settings state.
        # They get throwaway in-memory stores, isolated settings, and no
        # background timers, while a normal launch keeps the durable paths.
        if self._diagnostic_dir is not None:
            self.qsettings = QSettings(
                str(self._diagnostic_dir / "settings.ini"), QSettings.IniFormat
            )
        else:
            self.qsettings = QSettings("hatermedia", "Clipper")
        load_app_fonts()
        self.summary: AnalysisSummary | None = None
        self._live_done = 0
        self._live_clips = 0
        self.worker: AnalyzeWorker | None = None
        self.queue_worker: AnalyzeWorker | None = None
        self.export_worker: ExportWorker | None = None
        self._update_shutdown = False
        self.preview_dir = (
            self._diagnostic_dir / "previews"
            if self._diagnostic_dir is not None
            else library_preview_dir()
        )
        try:
            self.preview_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.preview_dir = Path(tempfile.mkdtemp(prefix="clipper-previews-"))
        self.files: list[Path] = []
        self.last_output_dir: str | None = None
        self.nvenc = False
        self._screenshot_path: Path | None = None
        self.library_scan_id = ""
        self.library_error = ""
        self.workflow_error = ""
        self._queue_job_id: str | None = None
        self._loading_meta = False
        self._meta_clip_id = ""
        self._meta_dirty = False
        self._library_dialog = None
        self._workflow_dialog = None
        if self._diagnostic_dir is not None:
            # auto_save=False keeps diagnostics entirely in memory: no scan
            # history is read, recovered, requeued, or written back.
            self.library = ClipLibrary(
                self._diagnostic_dir / "library" / "library.json"
            )
            self.workflow = ScanWorkflow(
                self._diagnostic_dir / "workflow.json", auto_save=False
            )
        else:
            try:
                self.library = ClipLibrary()
            except LibraryError as exc:
                self.library_error = str(exc)
                self.library = ClipLibrary(
                    Path(tempfile.mkdtemp(prefix="clipper-library-")) / "library.json"
                )
            try:
                self.workflow = ScanWorkflow()
                self.workflow.recover()
            except WorkflowError as exc:
                self.workflow_error = str(exc)
                self.workflow = ScanWorkflow(
                    Path(tempfile.mkdtemp(prefix="clipper-queue-")) / "workflow.json"
                )
        ai_state = ollama_status(timeout=1.5)
        self.ollama_ok = bool(ai_state.get("ok"))
        self.ollama_present = ollama_executable() is not None
        installed = {str(name).lower(): str(name) for name in ai_state.get("models", [])}
        self.installed_models = installed
        self.ai_server_url = str(self.qsettings.value("ai_server_url", "")).strip()
        self.ai_server_models: list[str] = []
        raw_server_models = str(self.qsettings.value("ai_server_models", "") or "")
        if raw_server_models:
            try:
                loaded_server_models = json.loads(raw_server_models)
                if isinstance(loaded_server_models, list):
                    self.ai_server_models = [
                        str(name) for name in loaded_server_models if str(name).strip()
                    ]
            except json.JSONDecodeError:
                self.ai_server_models = []
        self.gpu_vram_mb = nvidia_memory_mb()
        vision = [
            name for name in installed.values()
            if is_supported_vision_model(name)
        ]
        self.ai_models = vision
        self.bundled_models = [
            spec
            for spec in MODELS
            if spec.engine == "llamacpp" and spec.vision
        ]
        self.bundled_ready = [
            spec
            for spec in self.bundled_models
            if runtime_ready() and model_ready(spec)
        ]
        self.vlm_available = bool(self.bundled_ready)
        preferred_bundled = self._preferred_bundled_model()
        self.ai_default = (
            preferred_bundled.id
            if preferred_bundled is not None
            else (
                self.bundled_models[0].id
                if self.bundled_models
                else ""
            )
        )
        self.low_vram = bool(self.gpu_vram_mb and self.gpu_vram_mb <= 7000)
        self._detected_game: str | None = None
        self.update_release: ReleaseInfo | None = None
        self.update_installer: Path | None = None
        self.update_digest = ""
        self.compact_offer: compact_offer.CompactOffer | None = None
        self._compact_archive: Path | None = None
        self._compact_summary: dict = {}
        self._compact_staged: dict = {}
        # One recognized runner apply outcome may steer this launch once: a
        # failed/refused result becomes an explicit full-installer offer for the
        # same version, and a success clears that fallback. The ack keeps a
        # relaunch from re-showing an old attempt.
        self._compact_outcome_fallback_version = ""
        self._compact_outcome_message = ""
        self._compact_outcome_ack_value = ""
        # Automatic signed full-installer fallback. Empty means no fallback this
        # launch; "active" means its download/launch is in flight; "failed" keeps
        # the terminal copy from being replaced by a startup update pass.
        self._update_fallback_state = ""
        self._fallback_attempt: dict = {}
        self._compact_outcome_retry_done = False
        try:
            self._compact_outcome_fallback_version = str(
                self.qsettings.value("compact_outcome_fallback_version", "") or ""
            )
            self._compact_outcome_message = str(
                self.qsettings.value("compact_outcome_fallback_message", "") or ""
            )
        except Exception:  # noqa: BLE001 - settings are best effort
            pass
        self.update_check_worker: UpdateCheckWorker | None = None
        self.update_download_worker: UpdateDownloadWorker | None = None
        self.pending_verify_worker: PendingVerifyWorker | None = None
        # Incremented whenever a newer selection or download supersedes an
        # in-flight worker, so a stale queued signal can never act.
        self._update_generation = 0
        self._update_intent = ""
        # Token for the current verification pass; a stale worker payload is
        # ignored instead of clearing or acting on a newer one.
        self._update_pending_token = 0
        # Reason shown for a verified-but-manual update (e.g. a failed earlier
        # attempt), so a later click does not lose it.
        self._update_reason = ""
        self._closing = False
        # Set while the background AI-release thread is stopping a bundled
        # server, so a scan started right after a game closes cannot race the
        # stop and lose its model server.
        self._ai_release = threading.Event()
        # Bumped whenever a scan or export starts, so a game-triggered backend
        # release queued before it can detect the new job and stand down.
        self._job_epoch = 0
        self.pull_worker: OllamaPullWorker | None = None
        self.llama_install_worker: LlamaInstallWorker | None = None
        self._pending_model: str | None = None
        self.ollama_poll_timer = QTimer(self)
        self.ollama_poll_timer.setInterval(500)
        self.ollama_poll_timer.timeout.connect(self._poll_ollama_start)
        self.ollama_poll_deadline = 0.0
        self._view_release_only = False
        self._manual_update_check = False
        self._job_running = False

        try:
            bins = find_ffmpeg()
            self.ffmpeg_ok = True
            self.ffmpeg_text = ffmpeg_version(bins)
            self.nvenc = nvenc_available(bins)
        except Exception:
            self.ffmpeg_ok = False
            self.ffmpeg_text = "FFmpeg not found"
            self.nvenc = False

        self._build_ui()
        self._restore_settings()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self.size_grip = QSizeGrip(self)
        self.size_grip.setFixedSize(18, 18)
        self.size_grip.setToolTip("Drag to resize")
        self._position_size_grip()
        if initial_input:
            self.set_input(initial_input, scan=False)
        self._update_status()
        self.game_timer = QTimer(self)
        self.game_timer.timeout.connect(self._poll_game)
        self.workflow_timer = QTimer(self)
        self.workflow_timer.timeout.connect(self._poll_workflow)
        if not self._diagnostic:
            # Real sessions keep auto-updates, the pending-install resume, and
            # the watch/game pollers. Diagnostics never schedule an installer
            # and never start a poller that could discover or mutate a queue.
            QTimer.singleShot(600, self._surface_compact_outcome)
            QTimer.singleShot(800, self._resume_pending_update)
            QTimer.singleShot(2500, lambda: self.check_updates(manual=False))
            self.game_timer.start(5000)
            self.workflow_timer.start(10000)
            QTimer.singleShot(400, self._poll_game)
            QTimer.singleShot(1200, self._poll_workflow)
            QTimer.singleShot(900, self._show_storage_errors)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        # One mono face instance per view. QSS cannot address a single tree
        # column, so the timecode and score cells borrow this exact font.
        self._mono_font = QFont(TYPE.mono_family)
        self._mono_font.setPixelSize(TYPE.body)
        self._mono_font.setWeight(QFont.Weight.Normal)

        root = QWidget()
        root.setObjectName("Workspace")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        titlebar = QWidget()
        titlebar.setObjectName("TitleBar")
        titlebar.setStyleSheet(TITLEBAR_QSS)
        titlebar.setFixedHeight(56)
        header = QHBoxLayout(titlebar)
        header.setContentsMargins(18, 0, 0, 0)
        header.setSpacing(SPACE.sm)
        self._header_layout = header
        logo = QLabel()
        logo.setObjectName("BrandMark")
        logo.setAccessibleName("Clipper")
        if VIDEO_ICON.is_file():
            pix = QPixmap(str(VIDEO_ICON)).scaled(
                32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            logo.setPixmap(pix)
        header.addWidget(logo)
        brand_box = QVBoxLayout()
        brand_box.setSpacing(0)
        brand_line = QHBoxLayout()
        brand_line.setSpacing(SPACE.sm)
        brand = QLabel("CLIPPER")
        brand.setObjectName("Brand")
        version_label = QLabel(f"v{__version__}")
        version_label.setObjectName("BrandSub")
        brand_line.addWidget(brand)
        brand_line.addWidget(version_label)
        brand_line.addStretch(1)
        brand_box.addLayout(brand_line)
        header.addLayout(brand_box)
        header.addStretch(1)
        self.library_btn = QPushButton("Library")
        self.library_btn.setObjectName("HeaderButton")
        self.library_btn.setFixedHeight(SIZE.header_button)
        self.library_btn.setToolTip("Reopen a previous scan and keep your clip notes.")
        self.library_btn.clicked.connect(self.open_library)
        header.addWidget(self.library_btn)
        self.queue_btn = QPushButton("Queue")
        self.queue_btn.setObjectName("HeaderButton")
        self.queue_btn.setFixedHeight(SIZE.header_button)
        self.queue_btn.setToolTip("Watch folders, background scans, and pause/resume.")
        self.queue_btn.clicked.connect(self.open_workflow)
        header.addWidget(self.queue_btn)
        updates = QPushButton("Updates")
        updates.setObjectName("HeaderButton")
        updates.setFixedHeight(SIZE.header_button)
        updates.setToolTip("Check GitHub for a newer Clipper release")
        updates.clicked.connect(lambda: self.check_updates(manual=True))
        header.addWidget(updates)
        github = QPushButton("GitHub ↗")
        github.setObjectName("HeaderButton")
        github.setFixedHeight(SIZE.header_button)
        github.setToolTip("Open the Clipper GitHub repository")
        github.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://github.com/hatermedia/clipper"))
        )
        header.addWidget(github)
        header.addSpacing(SPACE.xs)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(0)
        minimize = QPushButton()
        minimize.setObjectName("WindowButton")
        minimize.setFixedSize(SIZE.caption_button_width, SIZE.caption_button_height)
        minimize.setIcon(_window_icon("min"))
        minimize.setIconSize(QSize(SIZE.caption_icon, SIZE.caption_icon))
        minimize.setFocusPolicy(Qt.NoFocus)
        minimize.setAccessibleName("Minimize")
        minimize.clicked.connect(self.showMinimized)
        controls.addWidget(minimize)

        self.max_btn = QPushButton()
        self.max_btn.setObjectName("WindowButton")
        self.max_btn.setFixedSize(SIZE.caption_button_width, SIZE.caption_button_height)
        self.max_btn.setIcon(_window_icon("max"))
        self.max_btn.setIconSize(QSize(SIZE.caption_icon, SIZE.caption_icon))
        self.max_btn.setFocusPolicy(Qt.NoFocus)
        self.max_btn.setAccessibleName("Maximize")
        self.max_btn.clicked.connect(self._toggle_maximize)
        controls.addWidget(self.max_btn)

        close = QPushButton()
        close.setObjectName("WindowClose")
        close.setFixedSize(SIZE.caption_button_width, SIZE.caption_button_height)
        close.setIcon(_window_icon("close"))
        close.setIconSize(QSize(SIZE.caption_icon, SIZE.caption_icon))
        close.setFocusPolicy(Qt.NoFocus)
        close.setAccessibleName("Close")
        close.clicked.connect(self.close)
        controls.addWidget(close)
        header.addLayout(controls)
        outer.addWidget(titlebar)

        content = QWidget()
        content.setObjectName("WorkspaceBody")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(18, 12, 18, 16)
        content_layout.setSpacing(SPACE.sm)
        outer.addWidget(content, 1)

        self.update_bar = QFrame()
        self.update_bar.setObjectName("UpdateBar")
        update_row = QHBoxLayout(self.update_bar)
        update_row.setContentsMargins(SPACE.md, 7, SPACE.sm, 7)
        update_row.setSpacing(SPACE.sm)
        self.update_label = QLabel("")
        self.update_label.setWordWrap(True)
        update_row.addWidget(self.update_label, 1)
        self.update_action = QPushButton("Download update")
        self.update_action.setObjectName("Accent")
        self.update_action.clicked.connect(self._update_action_clicked)
        update_row.addWidget(self.update_action)
        update_later = QPushButton("Later")
        update_later.clicked.connect(self._update_later)
        update_row.addWidget(update_later)
        self.update_bar.hide()
        content_layout.addWidget(self.update_bar)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setObjectName("WorkspaceSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(SIZE.splitter)
        content_layout.addWidget(splitter, 1)

        # ---------------- left inspector ----------------
        left_panel = QFrame()
        left_panel.setObjectName("Inspector")
        left_panel.setMinimumWidth(INSPECTOR_MIN_WIDTH)
        left_panel.setMaximumWidth(INSPECTOR_MAX_WIDTH)
        left_panel.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        left_shell = QVBoxLayout(left_panel)
        left_shell.setContentsMargins(0, 0, 0, 0)
        left_shell.setSpacing(0)

        left_scroll = QScrollArea()
        self.left_scroll = left_scroll
        left_scroll.setObjectName("InspectorScroll")
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        left_scroll.setAccessibleName("Settings and footage")
        controls = QWidget()
        controls.setObjectName("InspectorBody")
        left = QVBoxLayout(controls)
        left.setContentsMargins(16, 16, 16, SPACE.sm)
        left.setSpacing(SPACE.sm)

        left.addWidget(self._section("Footage"))
        path_row = QHBoxLayout()
        path_row.setSpacing(SPACE.sm)
        self.input_edit = QLineEdit()
        self.input_edit.setObjectName("FootagePath")
        self.input_edit.setPlaceholderText("No folder or video selected")
        self.input_edit.setToolTip("Folder or video file to scan.")
        self.input_edit.setAccessibleName("Footage folder or video")
        self.input_edit.editingFinished.connect(
            lambda: self.set_input(self.input_edit.text(), scan=False)
        )
        browse = QPushButton("Browse…")
        browse.setObjectName("BrowseInput")
        browse.setFixedWidth(88)
        browse.setToolTip("Choose a folder of gameplay videos.")
        browse.setAccessibleName("Browse for a gameplay folder")
        browse.clicked.connect(self.choose_input)
        path_row.addWidget(self.input_edit, 1)
        path_row.addWidget(browse)
        left.addLayout(path_row)

        self.drop = DropZone()
        self.drop.setFixedHeight(84)
        self.drop.pathDropped.connect(self._drop_input)
        self.drop.clicked.connect(self.choose_video)
        left.addWidget(self.drop)

        row = QHBoxLayout()
        row.setSpacing(SPACE.sm)
        self.recursive = ToggleRow("Include subfolders", show_state=False)
        self.recursive.setToolTip("Include videos inside subfolders.")
        self.recursive.setAccessibleName("Include videos in subfolders")
        row.addWidget(self.recursive)
        row.addStretch(1)
        self.scan_btn = QPushButton("Scan")
        self.scan_btn.setMinimumWidth(84)
        self.scan_btn.setToolTip("Find supported videos in the selected folder.")
        self.scan_btn.setAccessibleName("Scan for video files")
        self.scan_btn.clicked.connect(self.scan)
        row.addWidget(self.scan_btn)
        left.addLayout(row)

        self.file_list = QListWidget()
        self.file_list.setObjectName("FoundFiles")
        self.file_list.setMaximumHeight(76)
        self.file_list.setSelectionMode(QAbstractItemView.NoSelection)
        self.file_list.setAccessibleName("Videos found in the chosen folder")
        self.file_list.setVisible(False)
        left.addWidget(self.file_list)

        left.addSpacing(SPACE.xs)
        detection_header = QHBoxLayout()
        detection_header.setSpacing(SPACE.sm)
        detection_header.addWidget(self._section("Detection"))
        detection_header.addStretch(1)
        self.advanced_toggle = QPushButton("Advanced")
        self.advanced_toggle.setObjectName("Mono")
        self.advanced_toggle.setFixedWidth(104)
        self.advanced_toggle.setIcon(QIcon(CHEVRON_DOWN_ICON))
        self.advanced_toggle.setIconSize(QSize(12, 12))
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setToolTip(
            "Max clips, sample rate, proxy size, CPU cap, and pre/post-roll."
        )
        self.advanced_toggle.setAccessibleName("Advanced detection")
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        detection_header.addWidget(self.advanced_toggle)
        left.addLayout(detection_header)
        sensitivity_row = QHBoxLayout()
        sensitivity_row.setSpacing(SPACE.sm)
        sensitivity_label = QLabel("Sensitivity")
        sensitivity_label.setObjectName("FieldLabel")
        sensitivity_row.addWidget(sensitivity_label)
        sensitivity_row.addStretch(1)
        self.sensitivity_value = QLabel("50%")
        self.sensitivity_value.setObjectName("Status")
        self.sensitivity_value.setMinimumWidth(36)
        self.sensitivity_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        sensitivity_row.addWidget(self.sensitivity_value)
        sensitivity_row.addWidget(
            self._help(
                "Higher sensitivity finds more moments; lower is stricter. "
                "The director uses this as its keep threshold too."
            )
        )
        left.addLayout(sensitivity_row)
        self.sensitivity = QSlider(Qt.Horizontal)
        self.sensitivity.setRange(0, 100)
        self.sensitivity.setValue(50)
        self.sensitivity.setAccessibleName("Detection sensitivity")
        self.sensitivity.setToolTip("Higher finds more moments; lower is stricter.")
        self.sensitivity.valueChanged.connect(self._sensitivity_changed)
        left.addWidget(self.sensitivity)

        presets = QHBoxLayout()
        presets.setSpacing(SPACE.sm)
        self.preset_group = QButtonGroup(self)
        self.preset_group.setExclusive(True)
        self.preset_buttons: list[tuple[QPushButton, int]] = []
        for label, value, tip in (
            ("Strict", 32, "Fewer clips, higher confidence."),
            ("Balanced", 50, "The default mix of recall and precision."),
            ("Loose", 78, "More clips; expect more false positives."),
        ):
            button = QPushButton(label)
            button.setCheckable(True)
            button.setObjectName("Preset")
            button.setMinimumHeight(SIZE.control_min_height + 2)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setToolTip(tip)
            button.setAccessibleName(f"{label} sensitivity preset")
            button.clicked.connect(lambda _=False, v=value: self.sensitivity.setValue(v))
            self.preset_group.addButton(button)
            self.preset_buttons.append((button, value))
            presets.addWidget(button)
        left.addLayout(presets)
        self._sensitivity_changed(self.sensitivity.value())

        ai_group = QFrame()
        ai_group.setObjectName("Group")
        ai_group_layout = QVBoxLayout(ai_group)
        ai_group_layout.setContentsMargins(SPACE.md, SPACE.sm, SPACE.md, SPACE.md)
        ai_group_layout.setSpacing(SPACE.sm)

        ai_row = QHBoxLayout()
        ai_row.setSpacing(SPACE.sm)
        ai_title = QLabel("Local AI director")
        ai_title.setObjectName("Subhead")
        self.ai_state = QLabel("checking")
        self.ai_state.setObjectName("ToggleState")
        self.ai_state.setMinimumWidth(88)
        ai_title.setToolTip(
            "Vision, Whisper transcripts and optional audio review.\n"
            "Downloaded models run on this PC. A server you connect can receive samples."
        )
        ai_row.addWidget(ai_title)
        ai_row.addStretch(1)
        ai_row.addWidget(self.ai_state)
        ai_group_layout.addLayout(ai_row)

        ai_controls = QGridLayout()
        ai_controls.setHorizontalSpacing(SPACE.sm)
        ai_controls.setVerticalSpacing(SPACE.sm)
        ai_controls.setColumnStretch(0, 1)
        ai_label = QLabel("AI model")
        ai_label.setObjectName("FieldLabel")
        ai_controls.addWidget(ai_label, 0, 0)
        ai_controls.addWidget(
            self._help(
                "Watches the clip and reads the HUD.\n"
                "Plan for about 4 GB of VRAM for Lite, 8.5 GB for Standard "
                "or 10.5 GB for Google."
            ),
            0,
            1,
        )
        self.download_model_btn = QPushButton("Download")
        self.download_model_btn.setObjectName("Mono")
        self.download_model_btn.setFixedWidth(76)
        self.download_model_btn.clicked.connect(self._download_selected_model)
        self.download_model_btn.hide()
        ai_controls.addWidget(self.download_model_btn, 0, 2)
        self.ai_model = QComboBox()
        self.ai_model.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.ai_model.setMinimumContentsLength(8)
        self.ai_model.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.ai_model.setAccessibleName("Local AI vision model")
        self._populate_ai_model_combo()
        self.ai_model.setEnabled(self.vlm_available or bool(self.bundled_models))
        ai_controls.addWidget(self.ai_model, 1, 0, 1, 4)

        ears_label = QLabel("Audio ears")
        ears_label.setObjectName("FieldLabel")
        ai_controls.addWidget(ears_label, 2, 0)
        ai_controls.addWidget(
            self._help(
                "Optionally check clips for reactions such as laughter or excitement.\n"
                "The model can misread tone. Review its suggestions."
            ),
            2,
            1,
        )
        self.ai_ears_state = QLabel("")
        self.ai_ears_state.setObjectName("Muted")
        ai_controls.addWidget(self.ai_ears_state, 2, 2)
        self.ai_ears_combo = QComboBox()
        self.ai_ears_combo.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.ai_ears_combo.setMinimumContentsLength(8)
        self.ai_ears_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.ai_ears_combo.setToolTip(
            "Optional reaction analysis. Off skips this pass. "
            "Whisper transcription and audio tagging still run."
        )
        self.ai_ears_combo.setAccessibleName("Audio ears model")
        ai_controls.addWidget(self.ai_ears_combo, 3, 0, 1, 4)
        self.install_ears_btn = QPushButton("Install")
        self.install_ears_btn.setObjectName("Mono")
        self.install_ears_btn.setFixedWidth(76)
        self.install_ears_btn.setAccessibleName("Install audio review model")
        self.install_ears_btn.setToolTip("Install LFM3-Omni-2B for optional audio review.")
        self.install_ears_btn.clicked.connect(self._install_ears)
        self.install_ears_btn.setVisible(not model_ready(LFM3_OMNI_2B))
        ai_controls.addWidget(self.install_ears_btn, 2, 3)

        self.low_power = ToggleRow("Low-power mode", show_state=False)
        self.low_power.setToolTip(
            "One AI model at a time.\n"
            "Vision and audio models swap between passes.\n"
            "Also lowers threads and proxy resolution.\n"
            "Low or busy GPU memory may swap models even when off."
        )
        self.low_power.setAccessibleName("Low-power mode")
        self.game_guard = ToggleRow("Pause AI while gaming", show_state=False)
        self.game_guard.setChecked(True)
        self.game_guard.setToolTip(
            "Pause AI and free VRAM/RAM while a game is running.\n"
            "Analysis resumes when the game exits."
        )
        self.game_guard.setAccessibleName("Pause AI while gaming")
        # Stacked, not side by side: two pill rows in one line set a minimum
        # width near 420 and force the compact inspector to scroll sideways.
        power_row = QVBoxLayout()
        power_row.setSpacing(SPACE.sm)
        power_row.addWidget(self.low_power)
        power_row.addWidget(self.game_guard)
        ai_controls.addLayout(power_row, 4, 0, 1, 4)
        ai_group_layout.addLayout(ai_controls)
        self.ai_ears_combo.currentIndexChanged.connect(self._ears_changed)
        self._populate_ears_combo()

        self.ai_setup = QFrame()
        self.ai_setup.setObjectName("AiSetup")
        setup_layout = QVBoxLayout(self.ai_setup)
        setup_layout.setContentsMargins(SPACE.md, SPACE.sm, SPACE.md, SPACE.sm)
        setup_layout.setSpacing(SPACE.xs)
        self.ai_setup_title = QLabel("Local AI setup required")
        self.ai_setup_title.setObjectName("AiSetupTitle")
        setup_layout.addWidget(self.ai_setup_title)
        self.ai_setup_text = QLabel("")
        self.ai_setup_text.setObjectName("Muted")
        self.ai_setup_text.setWordWrap(True)
        setup_layout.addWidget(self.ai_setup_text)
        self.ai_setup_status = QLabel("")
        self.ai_setup_status.setObjectName("Muted")
        self.ai_setup_status.setTextFormat(Qt.PlainText)
        self.ai_setup_status.setWordWrap(True)
        self.ai_setup_status.hide()
        setup_layout.addWidget(self.ai_setup_status)
        setup_actions = QHBoxLayout()
        setup_actions.setSpacing(SPACE.sm)
        self.refresh_ai_btn = QPushButton("Refresh")
        self.refresh_ai_btn.setObjectName("Mono")
        self.refresh_ai_btn.clicked.connect(self._refresh_ai_models)
        setup_actions.addWidget(self.refresh_ai_btn)
        self.pull_ai_btn = QPushButton("Install model")
        self.pull_ai_btn.setObjectName("Mono")
        self.pull_ai_btn.clicked.connect(self._pull_ai_model)
        setup_actions.addWidget(self.pull_ai_btn)
        self.cancel_ai_btn = QPushButton("Cancel")
        self.cancel_ai_btn.setObjectName("Mono")
        self.cancel_ai_btn.clicked.connect(self._cancel_model_pull)
        self.cancel_ai_btn.setAccessibleName("Cancel the model setup")
        self.cancel_ai_btn.hide()
        setup_actions.addWidget(self.cancel_ai_btn)
        setup_actions.addStretch(1)
        setup_layout.addLayout(setup_actions)
        self.ai_setup_progress = QProgressBar()
        self.ai_setup_progress.setAccessibleName("AI file download progress")
        self.ai_setup_progress.setRange(0, 1000)
        self.ai_setup_progress.setTextVisible(False)
        self.ai_setup_progress.setFixedHeight(5)
        self.ai_setup_progress.hide()
        setup_layout.addWidget(self.ai_setup_progress)
        ai_group_layout.addWidget(self.ai_setup)
        left.addWidget(ai_group)
        self._update_ai_setup()

        gpu_row = QHBoxLayout()
        gpu_row.setSpacing(SPACE.sm)
        self.gpu = ToggleRow("Use NVIDIA GPU (NVENC)")
        self.gpu.setToolTip(
            "NVENC handles proxy encode and optional re-encode.\n"
            "Motion scoring uses OpenCV on the CPU; GPU scoring is not implemented."
        )
        self.gpu.setAccessibleName("Use NVIDIA GPU for NVENC")
        self.gpu_state = self.gpu.state_label
        gpu_row.addWidget(self.gpu)
        gpu_row.addWidget(
            self._help(
                "NVENC handles proxy encode and optional re-encode. OpenCV motion scoring "
                "and audio RMS stay on the CPU."
            )
        )
        gpu_row.addStretch(1)
        self.gpu_row = gpu_row
        self.gpu.setEnabled(self.nvenc)

        self.advanced = QFrame()
        self.advanced.setObjectName("Group")
        advanced_shell = QVBoxLayout(self.advanced)
        advanced_shell.setContentsMargins(SPACE.md, SPACE.sm, SPACE.md, SPACE.md)
        advanced_shell.setSpacing(SPACE.sm)
        advanced_title = QLabel("Advanced detection")
        advanced_title.setObjectName("Subhead")
        advanced_shell.addWidget(advanced_title)
        advanced_layout = QGridLayout()
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        advanced_layout.setHorizontalSpacing(SPACE.sm)
        advanced_layout.setVerticalSpacing(SPACE.sm)
        advanced_shell.addLayout(advanced_layout)

        def advanced_label(text: str, tip: str) -> QHBoxLayout:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(SPACE.xs)
            label = QLabel(text)
            label.setObjectName("FieldLabel")
            row.addWidget(label)
            row.addWidget(self._help(tip))
            row.addStretch(1)
            return row

        advanced_layout.addLayout(
            advanced_label(
                "Max clips",
                "Maximum number of highlights kept per video. Lower it for a short reel.",
            ),
            0,
            0,
        )
        self.max_clips = QSpinBox()
        self.max_clips.setRange(1, 200)
        self.max_clips.setValue(30)
        self.max_clips.setToolTip("Maximum highlights kept per video.")
        self.max_clips.setAccessibleName("Maximum clips per video")
        advanced_layout.addWidget(self.max_clips, 0, 1)
        advanced_layout.addLayout(
            advanced_label(
                "Sample FPS",
                "How many frames per second the visual detector checks. Higher catches "
                "faster flashes but uses more CPU.",
            ),
            1,
            0,
        )
        self.sample_fps = QComboBox()
        for label, value in (("2 fps", 2.0), ("4 fps", 4.0), ("8 fps", 8.0)):
            self.sample_fps.addItem(label, value)
        self.sample_fps.setCurrentIndex(1)
        self.sample_fps.setToolTip("Visual sampling rate for detection.")
        self.sample_fps.setAccessibleName("Sample frames per second")
        advanced_layout.addWidget(self.sample_fps, 1, 1)
        advanced_layout.addLayout(
            advanced_label(
                "Proxy width",
                "Width of the low-resolution copy used for motion scoring. Higher is "
                "more accurate; lower is faster.",
            ),
            2,
            0,
        )
        self.proxy_width = QComboBox()
        for label, value in (("256 px", 256), ("320 px", 320), ("480 px", 480)):
            self.proxy_width.addItem(label, value)
        self.proxy_width.setCurrentIndex(1)
        self.proxy_width.setToolTip("Resolution of the analysis-only proxy.")
        self.proxy_width.setAccessibleName("Analysis proxy width")
        advanced_layout.addWidget(self.proxy_width, 2, 1)
        advanced_layout.addLayout(
            advanced_label(
                "CPU threads",
                "Threads used by FFmpeg and the detectors. Balanced uses about half "
                "the cores; Low uses two; Max lets FFmpeg decide.",
            ),
            3,
            0,
        )
        self.threads = QComboBox()
        self.threads.addItem("Balanced", default_threads())
        self.threads.addItem("Low (2)", 2)
        self.threads.addItem("Max (all)", 0)
        self.threads.setToolTip("CPU thread cap for analysis and export.")
        self.threads.setAccessibleName("CPU thread cap")
        advanced_layout.addWidget(self.threads, 3, 1)
        pre_labels = QHBoxLayout()
        pre_labels.setSpacing(SPACE.xs)
        pre_label = QLabel("Pre-roll (s)")
        pre_label.setObjectName("FieldLabel")
        pre_labels.addWidget(pre_label)
        pre_labels.addWidget(
            self._help("Seconds kept before a detected peak. The director trims conversations to the spoken exchange.")
        )
        pre_labels.addStretch(1)
        advanced_layout.addLayout(pre_labels, 4, 0)
        post_labels = QHBoxLayout()
        post_labels.setSpacing(SPACE.xs)
        post_label = QLabel("Post-roll (s)")
        post_label.setObjectName("FieldLabel")
        post_labels.addWidget(post_label)
        post_labels.addWidget(
            self._help("Seconds kept after a detected peak. The director uses story boundaries for long interactions.")
        )
        post_labels.addStretch(1)
        advanced_layout.addLayout(post_labels, 4, 1)
        self.pre = QSpinBox()
        self.pre.setRange(0, 120)
        self.pre.setValue(8)
        self.pre.setAccessibleName("Pre-roll seconds")
        self.post = QSpinBox()
        self.post.setRange(0, 120)
        self.post.setValue(5)
        self.post.setAccessibleName("Post-roll seconds")
        advanced_layout.addWidget(self.pre, 5, 0)
        advanced_layout.addWidget(self.post, 5, 1)
        advanced_layout.addLayout(self.gpu_row, 6, 0, 1, 2)
        self.advanced.setVisible(False)
        left.addWidget(self.advanced)

        left.addStretch(1)
        quick_title = QLabel("Quick start")
        quick_title.setObjectName("Subhead")
        left.addWidget(quick_title)
        quick = QLabel(
            "1  Drop a video or choose a folder.\n"
            "2  Scan finds videos. Detect highlights suggests clips.\n"
            "3  Preview a clip, then export the checked clips."
        )
        quick.setObjectName("Muted")
        quick.setWordWrap(True)
        left.addWidget(quick)
        local_note = QLabel(
            "Local by default. A server you connect can receive frames, "
            "HUD crops, transcripts, and audio."
        )
        local_note.setObjectName("Muted")
        local_note.setWordWrap(True)
        left.addWidget(local_note)

        left_scroll.setWidget(controls)
        left_shell.addWidget(left_scroll, 1)

        footer = QFrame()
        footer.setObjectName("Footer")
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(16, SPACE.md, 16, 14)
        footer_layout.setSpacing(SPACE.sm)
        self.analyze_btn = QPushButton("Detect highlights")
        self.analyze_btn.setObjectName("Primary")
        self.analyze_btn.setMinimumHeight(40)
        self.analyze_btn.setToolTip(
            "Run the local AI director on the selected footage."
        )
        self.analyze_btn.setAccessibleName("Detect highlights")
        self.analyze_btn.clicked.connect(self.analyze)
        footer_layout.addWidget(self.analyze_btn)

        progress_row = QHBoxLayout()
        progress_row.setSpacing(SPACE.sm)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        # The in-bar percentage rendered #a0a0a8 over the accent chunk at
        # 1.12:1. The meter keeps its accessible value; the number moves to a
        # stable label with AA text ink on the panel.
        self.progress.setTextVisible(False)
        self.progress.setMinimumHeight(SIZE.progress_height)
        self.progress.setAccessibleName("Scan or export progress")
        self.progress.setAccessibleDescription("0 percent")
        progress_row.addWidget(self.progress, 1)
        self.progress_value = QLabel("0%")
        self.progress_value.setObjectName("ProgressValue")
        self.progress_value.setMinimumWidth(36)
        self.progress_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.progress_value.setAccessibleName("Progress percent")
        progress_row.addWidget(self.progress_value)
        footer_layout.addLayout(progress_row)
        # One signal keeps the number correct for every existing call site.
        self.progress.valueChanged.connect(self._progress_value_changed)
        status_row = QHBoxLayout()
        status_row.setSpacing(SPACE.sm)
        self.status = QLabel("ready")
        self.status.setObjectName("Status")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status.setAccessibleName("Status")
        status_row.addWidget(self.status, 1)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("Mono")
        self.cancel_btn.setFixedWidth(76)
        self.cancel_btn.setToolTip("Cancel the current scan or export.")
        self.cancel_btn.setAccessibleName("Cancel the current scan or export")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_current)
        status_row.addWidget(self.cancel_btn)
        footer_layout.addLayout(status_row)
        left_shell.addWidget(footer)

        splitter.addWidget(left_panel)

        # ---------------- right results ----------------
        right_panel = QFrame()
        right_panel.setObjectName("Results")
        right_panel.setMinimumWidth(RESULTS_MIN_WIDTH)
        right = QVBoxLayout(right_panel)
        right.setContentsMargins(16, 16, 16, 16)
        right.setSpacing(SPACE.sm)

        results_header = QHBoxLayout()
        results_header.setSpacing(SPACE.sm)
        results_header.addWidget(self._section("Highlights"))
        results_header.addStretch(1)
        self.summary_label = QLabel("Ready to scan")
        self.summary_label.setObjectName("Summary")
        self.summary_label.setAccessibleName("Highlight counts")
        results_header.addWidget(self.summary_label)
        self.select_all_btn = QPushButton("Select all")
        self.select_all_btn.setObjectName("Mono")
        self.select_all_btn.setToolTip("Check every detected clip for export.")
        self.select_all_btn.setAccessibleName("Select all clips")
        self.select_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        self.select_all_btn.hide()
        results_header.addWidget(self.select_all_btn)
        self.select_none_btn = QPushButton("None")
        self.select_none_btn.setObjectName("Mono")
        self.select_none_btn.setToolTip("Uncheck every clip.")
        self.select_none_btn.setAccessibleName("Select no clips")
        self.select_none_btn.clicked.connect(lambda: self._set_all_checked(False))
        self.select_none_btn.hide()
        results_header.addWidget(self.select_none_btn)
        right.addLayout(results_header)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(7)
        self.tree.setHeaderLabels(
            ["Keep", "Video", "Start", "End", "Length", "Score", "Why"]
        )
        self.tree.setObjectName("HighlightsTable")
        self.tree.setAccessibleName("Detected highlights")
        header = self.tree.headerItem()
        header.setTextAlignment(0, Qt.AlignCenter)
        header.setTextAlignment(5, Qt.AlignCenter)
        header.setToolTip(0, "Toggle a clip to include it in the export.")
        header.setToolTip(1, "Source video. Select a row to preview it below.")
        header.setToolTip(5, "AI confidence blended with the audio/motion score.")
        header.setToolTip(6, "Grounded reason: verified HUD text, a transcript quote, or a chat line.")
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)
        self.tree.setUniformRowHeights(True)
        self.tree.setAnimated(False)
        self.tree.setWordWrap(False)
        self.tree.setTextElideMode(Qt.ElideRight)
        self.tree.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        body_metrics = QFontMetrics(self._mono_font)
        # Measured against the shipped QSS: an item is font height plus the row
        # padding with no item border, and the view frame is the 2 px focus
        # border. Deriving both keeps the row floor honest at any token change.
        self._table_row_height = body_metrics.height() + 2 * SIZE.row_pad_y
        self._table_chrome_height = SIZE.table_header + 2 * SIZE.border_focus
        # Four full rows is the default floor. Compact-expanded drops to three
        # so the viewer keeps a usable height while the form is open.
        self.tree.setMinimumHeight(self._table_minimum(4))
        self.tree.header().setSectionsMovable(False)
        self.tree.header().setFixedHeight(SIZE.table_header)
        # DESIGN.md keeps the Keep column at 48. The header's minimum section
        # size must not exceed that, or Qt widens the column underneath it.
        self.tree.header().setMinimumSectionSize(SIZE.indicator_width + 18)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Fixed)
        self.tree.setColumnWidth(0, 48)
        self.tree.header().setSectionResizeMode(1, QHeaderView.Interactive)
        self.tree.setColumnWidth(1, 152)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(6, QHeaderView.Stretch)
        header.setTextAlignment(2, Qt.AlignCenter)
        header.setTextAlignment(3, Qt.AlignCenter)
        header.setTextAlignment(4, Qt.AlignCenter)
        self.tree.currentItemChanged.connect(self._show_preview)
        self.tree.itemDoubleClicked.connect(self._tree_double_clicked)
        self.tree.itemChanged.connect(self._clip_check_changed)

        table_wrap = QWidget()
        table_wrap.setObjectName("TableWrap")
        table_grid = QGridLayout(table_wrap)
        table_grid.setContentsMargins(0, 0, 0, 0)
        table_grid.setSpacing(0)
        table_grid.addWidget(self.tree, 0, 0)
        self.empty_highlights = QLabel(
            "<div style='text-align:center;'>"
            f"<div style='font-size:{TYPE.dialog_body}px; font-weight:600;"
            f" color:{COLORS.secondary};'>"
            "No highlights yet</div>"
            f"<div style='font-size:{TYPE.caption}px; color:{COLORS.placeholder};"
            " margin-top:5px;'>"
            "Run a scan to see clips here.<br>"
            "Each result shows the source, timing, score, and why it was kept."
            "</div></div>"
        )
        self.empty_highlights.setObjectName("EmptyState")
        self.empty_highlights.setTextFormat(Qt.RichText)
        self.empty_highlights.setAlignment(Qt.AlignCenter)
        self.empty_highlights.setWordWrap(True)
        self.empty_highlights.setAttribute(Qt.WA_TransparentForMouseEvents)
        table_grid.addWidget(self.empty_highlights, 0, 0, Qt.AlignCenter)

        self.detail_tabs = QTabWidget()
        self.detail_tabs.setObjectName("DetailTabs")
        self.detail_tabs.setMinimumHeight(COMPACT_PREVIEW_MIN_HEIGHT)
        self.detail_tabs.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.preview_player = InlineClipPreview()
        self.preview_player.setAccessibleName("Clip preview")
        self.detail_tabs.addTab(self.preview_player, "Preview")

        evidence_page = QWidget()
        evidence_page.setObjectName("EvidencePage")
        evidence_layout = QVBoxLayout(evidence_page)
        evidence_layout.setContentsMargins(SPACE.sm, SPACE.sm, SPACE.sm, SPACE.sm)
        evidence_layout.setSpacing(SPACE.sm)
        self.evidence = QTextBrowser()
        self.evidence.setObjectName("Evidence")
        self.evidence.setOpenExternalLinks(False)
        self.evidence.setAccessibleName("Evidence for the selected clip")
        self.evidence.setHtml(
            f"<div style='color:{COLORS.placeholder};'>Select a clip to see the transcript, "
            "HUD proof, audio signals, and model reasoning.</div>"
        )
        evidence_layout.addWidget(self.evidence, 1)
        meta_row = QHBoxLayout()
        meta_row.setSpacing(SPACE.sm)
        note_label = QLabel("Note")
        note_label.setObjectName("FieldLabel")
        meta_row.addWidget(note_label)
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("Clip note")
        self.note_edit.setToolTip("Saved locally with this clip in the Library.")
        self.note_edit.setAccessibleName("Clip note")
        self.note_edit.editingFinished.connect(self._save_clip_meta)
        self.note_edit.textEdited.connect(lambda _text: self._mark_meta_dirty())
        note_label.setBuddy(self.note_edit)
        meta_row.addWidget(self.note_edit, 1)
        tags_label = QLabel("Tags")
        tags_label.setObjectName("FieldLabel")
        meta_row.addWidget(tags_label)
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("tags, comma separated")
        self.tags_edit.setMaximumWidth(220)
        self.tags_edit.setToolTip("Saved locally. Use tags like funny, clutch, or to-post.")
        self.tags_edit.setAccessibleName("Clip tags")
        self.tags_edit.editingFinished.connect(self._save_clip_meta)
        self.tags_edit.textEdited.connect(lambda _text: self._mark_meta_dirty())
        tags_label.setBuddy(self.tags_edit)
        meta_row.addWidget(self.tags_edit)
        # Nothing is selected yet, so neither field has a clip to save into.
        self.note_edit.setEnabled(False)
        self.tags_edit.setEnabled(False)
        evidence_layout.addLayout(meta_row)
        self.detail_tabs.addTab(evidence_page, "Why this clip?")
        self.detail_tabs.setTabToolTip(0, "Poster frame and inline player for the selected clip.")
        self.detail_tabs.setTabToolTip(1, "Transcript, HUD proof, audio signals, and model reasoning.")

        self.table_preview_splitter = DetailSplitter(Qt.Vertical)
        self.table_preview_splitter.setObjectName("DetailSplitter")
        self.table_preview_splitter.setChildrenCollapsible(False)
        self.table_preview_splitter.setHandleWidth(SIZE.splitter)
        self.table_preview_splitter.addWidget(table_wrap)
        self.table_preview_splitter.addWidget(self.detail_tabs)
        # The pane holds the tab bar plus the player viewport.
        self.detail_tabs.setMinimumHeight(
            COMPACT_PREVIEW_MIN_HEIGHT + self._detail_chrome()
        )
        self.preview_player.setMinimumHeight(COMPACT_PREVIEW_MIN_HEIGHT)
        self.table_preview_splitter.setStretchFactor(0, DETAIL_INITIAL_SHARE[0])
        self.table_preview_splitter.setStretchFactor(1, DETAIL_INITIAL_SHARE[1])
        self._detail_user_moved = False
        self._detail_balancing = False
        self._export_settings_user_choice: bool | None = None
        self._export_settings_dirty = False
        self.table_preview_splitter.splitterMoved.connect(self._detail_moved)
        self.table_preview_splitter.resized.connect(self._balance_detail_splitter)
        right.addWidget(self.table_preview_splitter, 1)

        export_group = QFrame()
        export_group.setObjectName("Group")
        export_box = QVBoxLayout(export_group)
        # Dense but aligned: the 16 px surface edge stays horizontal, the block
        # spends its vertical budget on the form instead of padding.
        export_box.setContentsMargins(SPACE.md, SPACE.sm, SPACE.md, SPACE.sm)
        export_box.setSpacing(6)
        # One header row is always visible: title, the settings disclosure, the
        # active format summary, and both export actions.
        export_header = QHBoxLayout()
        export_header.setSpacing(SPACE.sm)
        export_title = QLabel("Export")
        export_title.setObjectName("Subhead")
        export_header.addWidget(export_title)
        self.export_settings_btn = QPushButton("Export settings")
        self.export_settings_btn.setObjectName("Mono")
        self.export_settings_btn.setCheckable(True)
        self.export_settings_btn.setChecked(True)
        self.export_settings_btn.setIcon(QIcon(CHEVRON_UP_ICON))
        self.export_settings_btn.setIconSize(QSize(12, 12))
        self.export_settings_btn.setMinimumWidth(
            _control_width(self.export_settings_btn)
        )
        self.export_settings_btn.setToolTip(
            "Folder, format, reframe, and filename. Collapses at compact heights "
            "so the clip list keeps four rows."
        )
        self.export_settings_btn.setAccessibleName("Export settings")
        self.export_settings_btn.toggled.connect(self._toggle_export_settings)
        export_header.addWidget(self.export_settings_btn)
        self.export_note = QLabel()
        self.export_note.setObjectName("Muted")
        self.export_note.setWordWrap(True)
        self.export_note.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.export_note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        export_header.addWidget(self.export_note, 1)
        self.export_all_btn = QPushButton("Export all")
        self.export_all_btn.setMinimumWidth(92)
        self.export_all_btn.setToolTip("Export every detected clip.")
        self.export_all_btn.setAccessibleName("Export all clips")
        self.export_all_btn.clicked.connect(lambda: self.export(selected_only=False))
        self.export_all_btn.setEnabled(False)
        export_header.addWidget(self.export_all_btn)
        self.export_btn = QPushButton("Export selected")
        self.export_btn.setObjectName("Primary")
        self.export_btn.setMinimumWidth(116)
        self.export_btn.setToolTip("Export only the checked clips.")
        self.export_btn.setAccessibleName("Export selected clips")
        self.export_btn.clicked.connect(lambda: self.export(selected_only=True))
        self.export_btn.setEnabled(False)
        export_header.addWidget(self.export_btn)
        export_box.addLayout(export_header)

        # Everything below is the disclosure body. The widgets are the same
        # objects with the same values and object names; only visibility moves.
        self.export_settings_body = QWidget()
        self.export_settings_body.setObjectName("ExportSettingsBody")
        export_layout = QGridLayout(self.export_settings_body)
        export_layout.setContentsMargins(0, 0, 0, 0)
        export_layout.setHorizontalSpacing(SPACE.sm)
        export_layout.setVerticalSpacing(6)
        export_layout.setColumnStretch(1, 1)
        export_box.addWidget(self.export_settings_body)
        output_label = QLabel("Folder")
        output_label.setObjectName("FieldLabel")
        export_layout.addWidget(output_label, 0, 0)
        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("Choose an output folder")
        self.output_edit.setAccessibleName("Export output folder")
        output_label.setBuddy(self.output_edit)
        export_layout.addWidget(self.output_edit, 0, 1)
        out_browse = QPushButton("Browse…")
        out_browse.setFixedWidth(88)
        out_browse.setToolTip("Choose an output folder.")
        out_browse.setAccessibleName("Browse for an output folder")
        out_browse.clicked.connect(self.choose_output)
        export_layout.addWidget(out_browse, 0, 2)

        format_label = QLabel("Format")
        format_label.setObjectName("FieldLabel")
        export_layout.addWidget(format_label, 1, 0)
        self.export_preset = QComboBox()
        self.export_preset.setAccessibleName("Export format")
        self.export_preset.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.export_preset.setMinimumContentsLength(12)
        for preset in preset_choices():
            self.export_preset.addItem(preset.label, preset.id)
            index = self.export_preset.count() - 1
            self.export_preset.setItemData(index, preset.description, Qt.ToolTipRole)
        self.export_preset.setToolTip(
            "All formats use only the first audio track, if present. Lossless cuts can start "
            "on an earlier keyframe. Choose H.264 or a creator preset for precise timing."
        )
        format_label.setBuddy(self.export_preset)
        export_layout.addWidget(self.export_preset, 1, 1)
        format_side = QHBoxLayout()
        format_side.setSpacing(SPACE.sm)
        reframe_label = QLabel("Reframe")
        reframe_label.setObjectName("FieldLabel")
        format_side.addWidget(reframe_label)
        self.reframe_mode = QComboBox()
        self.reframe_mode.setAccessibleName("Reframe mode")
        self.reframe_mode.addItem("Auto (action)", "auto")
        self.reframe_mode.addItem("Facecam", "facecam")
        self.reframe_mode.addItem("Center", "center")
        self.reframe_mode.setToolTip(
            "Auto follows the strongest motion. Facecam follows the largest "
            "stable face. Center uses a fixed crop."
        )
        reframe_label.setBuddy(self.reframe_mode)
        format_side.addWidget(self.reframe_mode)
        export_layout.addLayout(format_side, 1, 2)
        self.export_preset.currentIndexChanged.connect(self._export_preset_changed)

        name_label = QLabel("Name")
        name_label.setObjectName("FieldLabel")
        export_layout.addWidget(name_label, 2, 0)
        self.filename_edit = QLineEdit(DEFAULT_TEMPLATE)
        self.filename_edit.setAccessibleName("Export filename template")
        self.filename_edit.setToolTip(
            "Filename template. Tokens: {source} {index:02d} {start} {end} "
            "{duration} {score} {peak} {preset} {game} {date}."
        )
        name_label.setBuddy(self.filename_edit)
        export_layout.addWidget(self.filename_edit, 2, 1)
        reset_name = QPushButton("Reset")
        reset_name.setObjectName("Mono")
        reset_name.setFixedWidth(62)
        reset_name.setToolTip("Restore the default filename template.")
        reset_name.setAccessibleName("Reset the filename template")
        reset_name.clicked.connect(
            lambda: self.filename_edit.setText(DEFAULT_TEMPLATE)
        )
        export_layout.addWidget(reset_name, 2, 2)

        # Edits are tracked only so an automatic collapse never hides work.
        # Both the in-progress signal and the commit signal are observed, so a
        # value that changed and lost focus still counts as unsaved context.
        for edit in (self.output_edit, self.filename_edit):
            edit.textEdited.connect(self._mark_export_settings_dirty)
            edit.editingFinished.connect(self._mark_export_settings_dirty)
        for combo in (self.export_preset, self.reframe_mode):
            combo.activated.connect(self._mark_export_settings_dirty)
            combo.currentIndexChanged.connect(self._mark_export_settings_dirty)

        right.addWidget(export_group)

        export_footer = QHBoxLayout()
        export_footer.setSpacing(SPACE.sm)
        self.selection_label = QLabel("")
        self.selection_label.setObjectName("Muted")
        export_footer.addWidget(self.selection_label)
        self.export_status = QLabel("")
        self.export_status.setObjectName("Status")
        self.export_status.setWordWrap(True)
        self.export_status.setAccessibleName("Export status")
        export_footer.addWidget(self.export_status, 1)
        self.open_folder = QPushButton("Open folder")
        self.open_folder.setToolTip("Open the folder containing exported clips.")
        self.open_folder.setAccessibleName("Open the export folder")
        self.open_folder.setEnabled(False)
        self.open_folder.clicked.connect(self.open_output)
        export_footer.addWidget(self.open_folder)
        right.addLayout(export_footer)

        splitter.addWidget(right_panel)
        splitter.setSizes(
            [
                INSPECTOR_INITIAL_WIDTH,
                self.width() - INSPECTOR_INITIAL_WIDTH - 2 * 18,
            ]
        )
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        self.workspace_splitter = splitter

        self._order_tab_chain(
            [
                self.library_btn,
                self.queue_btn,
                updates,
                github,
                self.input_edit,
                browse,
                self.drop,
                self.recursive.switch,
                self.scan_btn,
                self.file_list,
                self.advanced_toggle,
                self.sensitivity,
                *[button for button, _value in self.preset_buttons],
                self.ai_model,
                self.download_model_btn,
                self.ai_ears_combo,
                self.install_ears_btn,
                self.low_power.switch,
                self.game_guard.switch,
                self.cancel_ai_btn,
                self.gpu.switch,
                self.analyze_btn,
                self.tree,
                self.preview_player.play_btn,
                self.detail_tabs,
                self.note_edit,
                self.tags_edit,
                self.export_settings_btn,
                self.export_all_btn,
                self.export_btn,
                self.output_edit,
                self.export_preset,
                self.reframe_mode,
                self.filename_edit,
                self.open_folder,
            ]
        )

    @staticmethod
    def _order_tab_chain(widgets: list[QWidget]) -> None:
        """Wire the tab order to the visual reading order, skipping hidden items."""

        chain = [widget for widget in widgets if isinstance(widget, QWidget)]
        for first, second in zip(chain, chain[1:]):
            try:
                QWidget.setTabOrder(first, second)
            except (RuntimeError, TypeError):
                continue

    def _section(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("Section")
        return label

    def _export_preset_changed(self) -> None:
        preset = preset_for(self.export_preset.currentData())
        tracked = (
            preset.width > 0
            and preset.height > 0
            and preset.reframe == "auto"
            and not preset.lossless
        )
        self.reframe_mode.setEnabled(tracked and not self._job_running)
        if preset.lossless:
            self.export_note.setText("Lossless cuts · First audio track only")
            self.export_note.setToolTip(preset.description)
        else:
            size = (
                f"{preset.width} x {preset.height}"
                if preset.width and preset.height
                else "source size"
            )
            codec = {"h264": "H.264", "hevc": "HEVC"}.get(preset.codec, preset.codec)
            self.export_note.setText(
                f"{preset.label} · {size} · {codec} · First audio track only"
            )
            self.export_note.setToolTip(f"{preset.description} Uses the first audio track, if present.")

    # ------------------------------------------------------ compact layout
    def _toggle_export_settings(self, expanded: bool) -> None:
        """A click on the disclosure is the user's choice and outranks height."""

        self._export_settings_user_choice = bool(expanded)
        # The user just made an explicit visibility decision, so any unsaved-work
        # flag has served its purpose and must not pin the next auto pass.
        self._export_settings_dirty = False
        self._set_export_settings_visible(bool(expanded))
        self._refresh_compact_layout()

    def _set_export_settings_visible(self, visible: bool) -> None:
        body = getattr(self, "export_settings_body", None)
        button = getattr(self, "export_settings_btn", None)
        if body is None or button is None:
            return
        body.setVisible(visible)
        button.blockSignals(True)
        button.setChecked(visible)
        button.blockSignals(False)
        button.setIcon(QIcon(CHEVRON_UP_ICON if visible else CHEVRON_DOWN_ICON))
        button.setToolTip(
            "Hide the folder, format, reframe, and filename controls."
            if visible
            else "Folder, format, reframe, and filename. Collapsed at compact "
            "heights so the clip list keeps four rows."
        )

    def _mark_export_settings_dirty(self, *_args) -> None:
        self._export_settings_dirty = True

    def _export_settings_holds_input(self) -> bool:
        """True while an automatic collapse would hide live focus or unsaved work.

        The unsaved-work flag outlives visibility on purpose: after a user
        collapse, editing a field a second time must still block an automatic
        collapse even though the body was hidden a moment earlier.
        """

        if getattr(self, "_export_settings_dirty", False):
            return True
        body = getattr(self, "export_settings_body", None)
        if body is None or not body.isVisibleTo(self):
            return False
        focus = QApplication.focusWidget()
        if focus is not None and (focus is body or body.isAncestorOf(focus)):
            return True
        for combo in (
            getattr(self, "export_preset", None),
            getattr(self, "reframe_mode", None),
        ):
            view = combo.view() if combo is not None else None
            if view is not None and view.isVisible():
                return True
        return False

    def _table_minimum(self, rows: int) -> int:
        """Height that shows *rows* full rows, from the measured row metrics."""

        row_height = getattr(self, "_table_row_height", 0)
        chrome = getattr(self, "_table_chrome_height", 0)
        return int(rows * row_height + chrome)

    def _set_table_row_floor(self, rows: int) -> None:
        if not getattr(self, "_table_row_height", 0):
            return
        height = self._table_minimum(rows)
        if self.tree.minimumHeight() != height:
            self.tree.setMinimumHeight(height)

    def _export_settings_open(self) -> bool:
        body = getattr(self, "export_settings_body", None)
        return bool(body is not None and body.isVisibleTo(self))

    def _apply_export_density(self) -> None:
        """One height branch: compact collapses the form, tall expands it.

        A click pins the state, so ordinary repeated resize cannot reopen or
        reclose the form under the pointer. An automatic collapse never fires
        while the form holds focus, an edit, or an open combo popup.
        """

        body = getattr(self, "export_settings_body", None)
        if body is None:
            return
        compact = self.height() <= COMPACT_EXPORT_HEIGHT
        choice = getattr(self, "_export_settings_user_choice", None)
        if choice is None:
            wanted = not compact
            if not wanted and self._export_settings_holds_input():
                wanted = True
        else:
            wanted = bool(choice)
        if body.isVisibleTo(self) != wanted:
            self._set_export_settings_visible(wanted)
        # Four rows are the target only when the form is closed or the window is
        # tall. Compact-expanded keeps three rows so the viewer stays usable.
        self._set_table_row_floor(3 if compact and wanted else 4)

    def _refresh_compact_layout(self) -> None:
        self._apply_export_density()
        self._balance_detail_splitter()

    def _show_storage_errors(self) -> None:
        message = self.library_error or self.workflow_error
        if not message:
            return
        self.status.setText(f"Local storage warning: {message}")
        self.library_btn.setToolTip(message)
        self.queue_btn.setToolTip(message)

    def _update_highlights_empty(self) -> None:
        self.empty_highlights.setVisible(
            self.tree.topLevelItemCount() == 0
        )

    # --------------------------------------------------------------- library
    def open_library(self) -> None:
        if self._busy():
            return
        dialog = LibraryDialog(self, self.library)
        self._library_dialog = dialog
        if dialog.exec() == QDialog.Accepted and dialog.selected_scan_id:
            self._load_library_scan(dialog.selected_scan_id)
        if self.library_scan_id and self.library_scan_id in dialog.deleted_ids:
            self.library_scan_id = ""
            self.status.setText(
                "The open scan was removed from the Library. "
                "Notes and decisions are no longer being saved."
            )
        self._library_dialog = None

    def _load_library_scan(self, scan_id: str, announce: bool = True) -> None:
        try:
            summary = self.library.load(scan_id)
        except LibraryError as exc:
            show_message(self, "Library", str(exc), kind="critical")
            return
        if summary is None:
            show_message(self, "Library", "That scan is no longer in the library.")
            return
        if not summary.scan_id:
            summary.scan_id = scan_id
        self.summary = summary
        self.library_scan_id = summary.scan_id
        self._live_done = 0
        self._live_clips = 0
        self.tree.clear()
        self.preview_player.clear()
        self._populate(summary)
        self.progress.setValue(100)
        self.open_folder.setEnabled(summary.total_clips > 0)
        self.export_status.setText("")
        missing = [
            analysis.name
            for analysis in summary.files
            if analysis.path and not Path(analysis.path).is_file()
        ]
        if missing:
            self.status.setText(
                f"Opened {summary.total_clips} clip(s). Source file missing: "
                f"{', '.join(missing[:3])}"
            )
        elif announce:
            self.status.setText(
                f"Opened {summary.total_clips} clip(s) from the Library."
            )

    # --------------------------------------------------------------- workflow
    def open_workflow(self) -> None:
        dialog = WorkflowDialog(self, self.workflow)
        self._workflow_dialog = dialog
        try:
            dialog.exec()
        finally:
            # The dialog may be closed by its own Close button, the titlebar,
            # or an escaped exception; never leave a stale reference behind.
            dialog.timer.stop()
            self._workflow_dialog = None
            self._update_queue_button()

    def _update_queue_button(self) -> None:
        if not hasattr(self, "queue_btn"):
            return
        pending = self.workflow.pending_count()
        active = self.workflow.active_count()
        if active:
            self.queue_btn.setText(f"Queue ({active})")
        elif pending:
            self.queue_btn.setText(f"Queue ({pending})")
        else:
            self.queue_btn.setText("Queue")
        self.queue_btn.setToolTip(
            f"{pending} waiting · {active} active. "
            "Watch folders, background scans, and pause/resume."
        )

    def _poll_workflow(self) -> None:
        if self._diagnostic or not hasattr(self, "workflow_timer"):
            return
        excluded: list[Path] = [library_dir()]
        output = self.output_edit.text().strip()
        if output:
            excluded.append(Path(output))
        try:
            added = self.workflow.discover(exclude=excluded)
        except Exception as exc:
            self.status.setText(f"Watch folder check failed: {exc}")
            added = []
        if self.workflow.last_error:
            self.status.setText(f"Queue storage warning: {self.workflow.last_error}")
        elif added:
            self.status.setText(
                f"Queued {len(added)} new recording(s)."
            )
        self._update_queue_button()
        if self.workflow.paused or self._busy():
            return
        job = self.workflow.next_job()
        if job is None:
            return
        if (
            self.workflow.idle_only
            and not job.manual
            and not is_system_idle(120)
        ):
            return
        if self.game_guard.isChecked() and self._pause_for_game():
            return
        self._start_queue_job(job)

    def _start_queue_job(self, job: QueueJob) -> None:
        if not self.ffmpeg_ok:
            self.workflow.fail(job.id, "FFmpeg is not available.")
            self.status.setText(f"Queue: {job.name} not started. FFmpeg is not available.")
            self._update_queue_button()
            return
        if not self._vision_ready() or (
            self._current_ears_model() and not self._ears_ready()
        ):
            self.workflow.fail(job.id, "Install a local AI model before queueing scans.")
            self.status.setText(
                f"Queue: {job.name} not started. Install a local AI model first."
            )
            self._update_queue_button()
            return
        running = self.workflow.mark_running(job.id)
        if running is None:
            return
        self._queue_job_id = job.id
        self.status.setText(f"Queue: scanning {job.name}…")
        self.progress.setValue(0)
        self._set_running(True)
        try:
            settings = self._build_settings()
        except Exception as exc:
            self._queue_job_id = None
            self.workflow.fail(job.id, str(exc))
            self.status.setText(f"Queue: {job.name} not started. {exc}")
            self._set_running(False)
            self._update_queue_button()
            return
        worker = AnalyzeWorker(
            job.path,
            settings,
            job.recursive,
            self.preview_dir,
            exclude=self._output_exclude(),
        )
        worker.progress.connect(
            lambda fraction, message, jid=job.id: self._on_queue_progress(
                jid, fraction, message
            )
        )
        worker.done.connect(
            lambda summary, jid=job.id: self._on_queue_done(jid, summary)
        )
        worker.failed.connect(
            lambda message, jid=job.id: self._on_queue_failed(jid, message)
        )
        self.queue_worker = worker
        self._job_epoch += 1
        worker.start()
        self._update_queue_button()

    def _on_queue_progress(self, job_id: str, fraction: float, message: str) -> None:
        self.progress.setValue(int(max(0.0, min(1.0, fraction)) * 100))
        if message:
            self.status.setText(f"Queue: {message}")
        job = self.workflow.job(job_id)
        last = job.progress if job is not None else 0.0
        if fraction >= 1.0 or fraction - last >= 0.02:
            self.workflow.update_progress(job_id, fraction, message)

    def _on_queue_done(self, job_id: str, summary: AnalysisSummary) -> None:
        """Finish a queue job only once its result is durable in the Library.

        A failed Library write leaves the scan unrecorded, so the job must not
        report Done and the source files must not be marked seen; otherwise a
        watch folder would silently drop footage that was never saved.
        """

        failed = [item for item in summary.files if item.error]
        scan_id = ""
        saved = ""
        error = ""
        try:
            try:
                self.library.save(summary)
                scan_id = summary.scan_id
                saved = f" {summary.total_clips} clip(s) saved to Library."
                error = ""
            except (LibraryError, OSError, TypeError, ValueError) as exc:
                scan_id = ""
                saved = ""
                error = str(exc).strip() or "Library save failed."
            if error:
                message = f"Library save failed: {error}"
                if failed:
                    message = f"{message}. {str(failed[0].error or '').strip()}"
                self.workflow.fail(job_id, message)
            else:
                seen = [
                    analysis.path
                    for analysis in summary.files
                    if analysis.path and not analysis.error
                ]
                if seen:
                    try:
                        self.workflow.mark_seen(seen)
                    except WorkflowError:
                        pass
                if failed:
                    # The queue must not treat a GPU failure as a finished
                    # recording.
                    reason = str(failed[0].error or "scan failed").strip()
                    self.workflow.fail(job_id, reason)
                else:
                    self.workflow.finish(
                        job_id, scan_id=scan_id, clips=summary.total_clips
                    )
        finally:
            self._queue_job_id = None
            self.queue_worker = None
            self._set_running(False)
            self.progress.setValue(100 if not failed and not error else 0)
            job = self.workflow.job(job_id)
            name = job.name if job is not None else "recording"
            if failed:
                self.status.setText(
                    f"Queue: {name} failed. {str(failed[0].error or '').strip()}"
                )
            elif error:
                self.status.setText(
                    f"Queue: {name} failed. Library save failed: {error} "
                    "Clips stay queued so nothing is marked as seen."
                )
            else:
                self.status.setText(f"Queue: {name} finished.{saved}")
                if self.summary is None and scan_id:
                    self._load_library_scan(scan_id, announce=False)
            self._update_queue_button()

    def _on_queue_failed(self, job_id: str, message: str) -> None:
        if message == "Cancelled":
            self.workflow.cancel(job_id)
            self.status.setText("Queue: scan cancelled.")
        else:
            self.workflow.fail(job_id, message)
            self.status.setText(f"Queue: scan failed. {message}")
        self._queue_job_id = None
        self.queue_worker = None
        self._set_running(False)
        self.progress.setValue(0)
        self._update_queue_button()

    def _select_ai_model(self, model: str | None) -> None:
        if not model:
            return
        index = self.ai_model.findData(model)
        if index >= 0:
            self.ai_model.blockSignals(True)
            self.ai_model.setCurrentIndex(index)
            self.ai_model.blockSignals(False)
            if model != CONNECT_SERVER:
                self._previous_ai_model = model
                self._update_ai_model_text()

    def _current_ai_model(self) -> str:
        value = self.ai_model.currentData()
        return str(value) if value else ""

    def _add_combo_header(self, combo: QComboBox, text: str) -> None:
        combo.addItem(text)
        index = combo.count() - 1
        item = combo.model().item(index)
        if item is not None:
            item.setFlags(Qt.NoItemFlags)
            font = item.font()
            font.setBold(True)
            item.setFont(font)
            item.setForeground(QColor("#8f8f98"))
        combo.setItemData(index, None, Qt.UserRole)

    def _first_combo_model(self, combo: QComboBox) -> int:
        for index in range(combo.count()):
            if combo.itemData(index) not in (None, "", CONNECT_SERVER):
                return index
        return -1

    def _populate_ai_model_combo(self, preferred: str | None = None) -> None:
        selected = self._current_ai_model()
        if selected == CONNECT_SERVER:
            selected = ""
        selected = selected or preferred or self.ai_default
        self.ai_model.blockSignals(True)
        self.ai_model.clear()
        if self.bundled_models:
            self._add_combo_header(self.ai_model, "Managed by Clipper")
            for spec in self.bundled_models:
                ready = runtime_ready() and model_ready(spec)
                size_gb = sum(item.size for item in spec.files) / 1e9
                # Short enough to survive a 340 rail: the full sentence is in
                # the tooltip and the separate size label below the picker.
                suffix = "" if ready else f" · {size_gb:.1f} GB"
                self.ai_model.addItem(
                    f"{spec.tier}: {spec.name}{suffix}", spec.id
                )
                index = self.ai_model.count() - 1
                status = (
                    "Installed"
                    if ready
                    else f"Needs a {size_gb:.1f} GB download"
                )
                self.ai_model.setItemData(
                    index,
                    f"{spec.tier}: {spec.name}\n{spec.description}\n"
                    f"{status} · about {spec.vram_gb:.1f} GB VRAM.",
                    Qt.ToolTipRole,
                )
                self.ai_model.setItemData(
                    index, f"{spec.tier}: {spec.name}", Qt.AccessibleTextRole
                )
        if self.ai_server_models:
            self._add_combo_header(self.ai_model, "Local server")
            for model in sorted(self.ai_server_models, key=str.lower):
                self.ai_model.addItem(model, SERVER_PREFIX + model)
                index = self.ai_model.count() - 1
                self.ai_model.setItemData(
                    index,
                    f"{model}\n{self.ai_server_url}\n"
                    "Explicitly added local server model. It must support "
                    "vision and JSON responses for the Director.",
                    Qt.ToolTipRole,
                )
        self.ai_model.addItem("Connect local server…", CONNECT_SERVER)
        self.ai_model.setItemData(
            self.ai_model.count() - 1,
            "Connect an OpenAI-compatible local server "
            "(LM Studio, llama.cpp, vLLM, or Jan).",
            Qt.ToolTipRole,
        )
        if self.ai_model.count() == 0:
            self.ai_model.addItem("No supported vision model installed", None)
            item = self.ai_model.model().item(0)
            if item is not None:
                item.setEnabled(False)
        self.ai_model.blockSignals(False)
        self._select_ai_model(selected)
        if not self._current_ai_model():
            index = self._first_combo_model(self.ai_model)
            if index >= 0:
                self.ai_model.blockSignals(True)
                self.ai_model.setCurrentIndex(index)
                self.ai_model.blockSignals(False)
        self._previous_ai_model = self._current_ai_model()
        self._update_ai_model_text()

    def _update_ai_model_text(self) -> None:
        """Put the full picker text where it cannot elide.

        The rail is 340 to 460 DIP, so a long installed name can still run past
        it even with a shortened suffix. The tooltip and accessible description
        carry the whole item text plus the VRAM context; the download size is
        already in the dialog text and the Download button's own tooltip.
        """

        combo = getattr(self, "ai_model", None)
        if combo is None:
            return
        item_text = combo.currentText()
        # The rail can elide a long installed name; the tooltip always carries
        # the whole item text plus the VRAM context that used to be the only
        # tooltip here.
        lines = [item_text]
        if self.gpu_vram_mb:
            lines.append(
                f"{self.gpu_vram_mb} MB VRAM. "
                "Lite ~4 GB · Standard ~8.5 GB · Google ~10.5 GB."
            )
        elif not self._vision_ready():
            lines.append(
                "Download the selected model or connect a local server."
            )
        tooltip = "\n".join(lines)
        combo.setToolTip(tooltip)
        combo.setAccessibleDescription(tooltip)

    def _ai_model_changed(self) -> None:
        model = self._current_ai_model()
        if model == CONNECT_SERVER:
            previous = getattr(self, "_previous_ai_model", "")
            self._connect_local_server(previous)
            return
        self._previous_ai_model = model
        self._update_ai_model_text()
        self._update_ai_state()

    def _connect_local_server(self, previous: str = "") -> None:
        url, ok = QInputDialog.getText(
            self,
            "Connect local server",
            "OpenAI-compatible server URL:",
            text=self.ai_server_url or "http://127.0.0.1:1234",
        )
        if not ok or not url.strip():
            self._select_ai_model(previous)
            return
        try:
            base = normalize_server_url(url)
        except ValueError as exc:
            show_message(self, "Local server", str(exc), kind="warning")
            self._select_ai_model(previous)
            return
        if not server_url_is_local(base):
            detail = (
                "This server is not on this PC or your local network. Clipper will "
                "send video frames, HUD crops, transcripts, and audio clips to it."
            )
            if server_url_is_plaintext_remote(base):
                detail += " The URL uses plain HTTP, so that data is not encrypted."
            if not ask_confirm(
                self,
                "Remote AI server",
                detail + "\n\nUse this server anyway?",
                confirm="Use server",
                cancel="Cancel",
                kind="warning",
            ):
                self._select_ai_model(previous)
                return
        try:
            request = urllib.request.Request(
                f"{base}/v1/models",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=4) as response:
                payload = json.load(response)
        except Exception as exc:
            show_message(
                self,
                "Local server",
                f"Could not read models from {base}.\n\n{exc}",
                kind="warning",
            )
            self._select_ai_model(previous)
            return
        items = payload.get("data") if isinstance(payload, dict) else None
        if not items and isinstance(payload, dict):
            items = payload.get("models")
        model_ids: list[str] = []
        for item in items or []:
            if isinstance(item, dict):
                name = item.get("id") or item.get("name")
            else:
                name = item
            if name and str(name).strip():
                model_ids.append(str(name).strip())
        model_ids = sorted(set(model_ids), key=str.lower)
        if not model_ids:
            show_message(
                self,
                "Local server",
                "The server responded, but it did not expose any model IDs.",
                kind="warning",
            )
            self._select_ai_model(previous)
            return
        model, ok = QInputDialog.getItem(
            self,
            "Choose a model",
            f"Models available on {base}:",
            model_ids,
            0,
            False,
        )
        if not ok or not model:
            self._select_ai_model(previous)
            return
        if base != self.ai_server_url:
            self.ai_server_models = []
        self.ai_server_url = base
        if model not in self.ai_server_models:
            self.ai_server_models.append(model)
        self.ai_server_models.sort(key=str.lower)
        self._populate_ai_model_combo()
        self._select_ai_model(f"{SERVER_PREFIX}{model}")
        if not self._diagnostic:
            self._save_settings()
        self._update_ai_state()

    def _preferred_bundled_model(self):
        ready = list(getattr(self, "bundled_ready", []))
        if not ready:
            return None
        vram = int(getattr(self, "gpu_vram_mb", 0) or 0)
        if vram > 0:
            fitting = [
                spec for spec in ready if vram >= spec.vram_gb * 1024 + 512
            ]
            if fitting:
                return max(fitting, key=lambda spec: spec.vram_gb)
        return min(ready, key=lambda spec: spec.vram_gb)

    def _current_ears_model(self) -> str:
        value = self.ai_ears_combo.currentData()
        return str(value) if value else ""

    def _ollama_has(self, model: str) -> bool:
        wanted = model.strip().lower()
        if not wanted:
            return False
        for name in self.installed_models.values():
            key = name.lower()
            if key == wanted or key.split(":", 1)[0] == wanted:
                return True
        return False

    def _vision_ready(self) -> bool:
        model = self._current_ai_model()
        if not model or model == CONNECT_SERVER:
            return False
        if model.startswith(SERVER_PREFIX):
            return bool(self.ai_server_url) and model[len(SERVER_PREFIX):] in self.ai_server_models
        spec = next((item for item in MODELS if item.id == model), None)
        if spec is not None:
            return runtime_ready() and model_ready(spec)
        return self.ollama_ok and self._ollama_has(model)

    def _ears_ready(self) -> bool:
        model = self._current_ears_model()
        if not model:
            return True
        spec = next(
            (
                item
                for item in MODELS
                if item.id == model and item.audio
            ),
            None,
        )
        if spec is not None:
            return runtime_ready() and model_ready(spec)
        return self.ollama_ok and self._ollama_has(model)

    def _populate_ears_combo(self, preferred: str | None = None) -> None:
        # "" is an explicit Off. A refresh must honor even an unsaved change.
        # Only first launch without a saved choice defaults to a ready LFM3.
        selected = preferred
        if selected is None:
            selected = (
                self._current_ears_model()
                if self.ai_ears_combo.count()
                else str(self.qsettings.value("ai_ears_model", LFM3_OMNI_2B.id))
            )
        self.ai_ears_combo.blockSignals(True)
        self.ai_ears_combo.clear()
        self.ai_ears_combo.addItem("Off", "")
        if model_ready(LFM3_OMNI_2B) and runtime_ready():
            self._add_combo_header(self.ai_ears_combo, "Managed by Clipper")
            self.ai_ears_combo.addItem(LFM3_OMNI_2B.name, LFM3_OMNI_2B.id)
        elif self._ollama_has("lfm3-omni"):
            self._add_combo_header(self.ai_ears_combo, "Ollama")
            self.ai_ears_combo.addItem("LFM3-Omni", "lfm3-omni")
        # Unavailable choices stay Off; never substitute a different provider.
        self.ai_ears_combo.setCurrentIndex(max(0, self.ai_ears_combo.findData(selected)))
        self.ai_ears_combo.blockSignals(False)
        self._update_ears_state()

    def _update_ears_state(self) -> None:
        model = self._current_ears_model()
        if not model:
            self.ai_ears_state.setText("")
        elif self._ears_ready():
            self.ai_ears_state.setText("")
        elif not (model_ready(LFM3_OMNI_2B) and runtime_ready()):
            self.ai_ears_state.setText("2.0 GB download")
        else:
            self.ai_ears_state.setText("not ready")
        self.install_ears_btn.setVisible(
            not (model_ready(LFM3_OMNI_2B) and runtime_ready())
        )

    def _ears_changed(self) -> None:
        self._update_ears_state()
        self._update_ai_state()

    def _download_selected_model(self) -> None:
        spec = next(
            (item for item in MODELS if item.id == self._current_ai_model()),
            None,
        )
        if spec is not None:
            self._start_model_install(spec, for_ears=False)

    def _install_ears(self) -> None:
        self._start_model_install(LFM3_OMNI_2B, for_ears=True)

    def _start_model_install(self, spec: ModelSpec, *, for_ears: bool) -> None:
        if self.llama_install_worker is not None or self._job_running:
            return
        if runtime_ready() and model_ready(spec):
            self._refresh_ai_models()
            return
        if not self._confirm_model_license(spec) or self._job_running:
            return
        worker = LlamaInstallWorker(spec, for_ears=for_ears)
        worker.progress.connect(self._llama_install_progress)
        worker.status.connect(self._model_install_status)
        worker.done.connect(self._model_install_done)
        worker.finished.connect(worker.deleteLater)
        self.llama_install_worker = worker
        self._set_ai_setup_busy(True)
        self.ai_setup_status.setText(f"Preparing {spec.name}...")
        self.ai_setup_status.show()
        self.status.setText("Setting up local AI...")
        self._update_ai_state()
        QTimer.singleShot(0, self._reveal_ai_setup)
        worker.start()

    def _model_install_status(self, message: str) -> None:
        worker = self.llama_install_worker
        if worker is not None and not worker.cancelled:
            self.ai_setup_status.setText(message)

    def _confirm_model_license(self, spec: ModelSpec) -> bool:
        """Show the model's licence once before its first download."""

        key = f"license_accepted/{spec.id}"
        if str(self.qsettings.value(key, "")) == spec.license:
            return True
        size = sum(item.size for item in spec.files) / 1e9
        files = f"Model: {size:.2f} GB."
        if not runtime_ready():
            runtime_mb = sum(item.size for item in RUNTIME_FILES) / 1e6
            files += f" Runtime: {runtime_mb:.0f} MB."
        terms = (
            " Check the commercial terms, including the US$10 million "
            "annual revenue threshold."
            if spec.id == LFM3_OMNI_2B.id else ""
        )
        accepted = ask_confirm(
            self,
            f"{spec.name} licence",
            f"{files}\n"
            f"By downloading you agree to the {spec.license}.{terms}",
            detail=f"Review the terms:\n{spec.license_url}",
            confirm="Agree and download",
            cancel="Cancel",
        )
        if accepted:
            self.qsettings.setValue(key, spec.license)
        return accepted

    def _model_install_done(self, ok: bool, message: str) -> None:
        worker = self.llama_install_worker
        if worker is None or self._closing:
            return
        self.llama_install_worker = None
        self._set_ai_setup_busy(False)
        self._refresh_ai_models()
        if ok and worker.for_ears and not worker.cancelled:
            self._populate_ears_combo(worker.spec.id)
            self._update_ai_state()
        if not self._job_running:
            self.status.setText(message if ok or worker.cancelled else "Model setup failed.")
        if not ok:
            self.ai_setup_status.setText(message)
            self.ai_setup_status.show()
            if not worker.cancelled:
                show_message(self, "Model download", message, kind="warning")

    def _llama_install_progress(self, done: int, total: int) -> None:
        worker = getattr(self, "llama_install_worker", None)
        if worker is not None and worker.cancelled:
            return
        if total > 0:
            self.ai_setup_progress.setRange(0, 1000)
            percent = max(0, min(1000, int(done * 1000 // total)))
            self.ai_setup_progress.setValue(percent)
            self.ai_setup_status.setText(
                f"Current file: {done / 1e6:.0f} / {total / 1e6:.0f} MB "
                f"({max(0, min(100, int(done * 100 // total)))}%)"
            )
        else:
            self.ai_setup_progress.setRange(0, 0)
            self.ai_setup_status.setText(
                f"Current file: {done / 1e6:.0f} MB downloaded"
            )

    def _help(self, text: str) -> QLabel:
        return HelpLabel(text)

    # ------------------------------------------------------------- settings
    def _restore_settings(self) -> None:
        self.sensitivity.setValue(int(self.qsettings.value("sensitivity", 50)))
        self.pre.setValue(int(self.qsettings.value("pre", 8)))
        self.post.setValue(int(self.qsettings.value("post", 5)))
        self.recursive.setChecked(self.qsettings.value("recursive", "false") in (True, "true"))
        # New key so the old "off by default" setting does not stick after upgrade.
        if self.qsettings.contains("gpu_v2"):
            gpu_default = self.qsettings.value("gpu_v2", "false") in (True, "true")
        else:
            gpu_default = self.nvenc
        self.gpu.setChecked(bool(gpu_default) and self.nvenc)
        self.low_power.setChecked(self.qsettings.value("low_power", "false") in (True, "true"))
        self.low_power.toggled.connect(self._low_power_changed)
        self.gpu.toggled.connect(self._gpu_changed)
        self.gpu.setEnabled(self.nvenc)
        self._gpu_changed(self.gpu.isChecked())

        stored_model = str(self.qsettings.value("ai_model", ""))
        if stored_model:
            self._select_ai_model(stored_model)
        guard_default = self.qsettings.value("game_guard", "true") in (True, "true")
        self.game_guard.setChecked(bool(guard_default))
        self.game_guard.toggled.connect(lambda _: self._poll_game())
        self.ai_model.currentIndexChanged.connect(self._ai_model_changed)
        self._update_ai_state()
        self.input_edit.setText(str(self.qsettings.value("input", "")))
        self.input_edit.setCursorPosition(0)
        self.output_edit.setText(str(self.qsettings.value("output", "")))
        self.output_edit.setCursorPosition(0)
        preset_id = str(self.qsettings.value("export_preset", "lossless"))
        preset_index = self.export_preset.findData(preset_id)
        if preset_index >= 0:
            self.export_preset.setCurrentIndex(preset_index)
        reframe_value = str(self.qsettings.value("reframe_mode", "auto"))
        reframe_index = self.reframe_mode.findData(reframe_value)
        if reframe_index >= 0:
            self.reframe_mode.setCurrentIndex(reframe_index)
        self.filename_edit.setText(
            str(self.qsettings.value("filename_template", DEFAULT_TEMPLATE))
        )
        geometry = self.qsettings.value("geometry")
        if geometry:
            self.restoreGeometry(geometry)
        self._clamp_to_screen()
        self._low_power_changed(self.low_power.isChecked())
        self._update_status()
        self._update_queue_button()
        self._export_preset_changed()
        QTimer.singleShot(0, self.input_edit.setFocus)

    def _save_settings(self) -> None:
        self.qsettings.setValue("sensitivity", self.sensitivity.value())
        self.qsettings.setValue("pre", self.pre.value())
        self.qsettings.setValue("post", self.post.value())
        self.qsettings.setValue("recursive", self.recursive.isChecked())
        self.qsettings.setValue("gpu_v2", self.gpu.isChecked())
        saved_ai_model = self._current_ai_model()
        if saved_ai_model == CONNECT_SERVER:
            saved_ai_model = str(getattr(self, "_previous_ai_model", "") or "")
        self.qsettings.setValue("ai_model", saved_ai_model)
        self.qsettings.setValue("ai_ears_model", self._current_ears_model())
        self.qsettings.setValue("ai_server_url", self.ai_server_url)
        self.qsettings.setValue(
            "ai_server_models", json.dumps(self.ai_server_models)
        )
        for stale_key in ("ai_v2", "ai_mode", "ai_game"):
            self.qsettings.remove(stale_key)
        self.qsettings.setValue("game_guard", self.game_guard.isChecked())
        self.qsettings.setValue("low_power", self.low_power.isChecked())
        self.qsettings.setValue("input", self.input_edit.text())
        self.qsettings.setValue("output", self.output_edit.text())
        self.qsettings.setValue("export_preset", self.export_preset.currentData())
        self.qsettings.setValue("reframe_mode", self.reframe_mode.currentData())
        self.qsettings.setValue("filename_template", self.filename_edit.text())
        self.qsettings.setValue("geometry", self.saveGeometry())

    # --------------------------------------------------------------- updates
    def check_updates(self, manual: bool = False) -> None:
        if self._diagnostic or self._update_shutdown:
            return
        if getattr(self, "_update_fallback_state", "") == "active":
            return
        if getattr(self, "_update_fallback_state", "") == "failed" and not manual:
            # The terminal fallback copy stays up for this launch; a manual check
            # may still refresh it.
            return
        if self.update_check_worker is not None and self.update_check_worker.isRunning():
            return
        self._manual_update_check = manual
        if manual:
            self.update_label.setText("Checking GitHub for updates…")
            self.update_action.setText("Checking…")
            self.update_action.setEnabled(False)
            self.update_bar.show()
        generation = self._update_generation
        worker = UpdateCheckWorker(force=manual)
        worker.status.connect(
            lambda text, gen=generation: self._update_check_status(text, gen)
        )
        worker.found.connect(
            lambda release, offer, gen=generation: self._update_found(
                release, offer, gen
            )
        )
        worker.failed.connect(
            lambda message, gen=generation: self._update_check_failed(message, gen)
        )
        worker.finished.connect(worker.deleteLater)
        self.update_check_worker = worker
        worker.start()

    def _update_check_status(self, text: str, generation: int | None = None) -> None:
        """Paint progress from the check worker without stealing a visible bar."""

        if self._update_generation_guard(generation):
            return
        if not self._manual_update_check:
            return
        self.update_label.setText(text)

    def _update_generation_guard(self, generation: int | None) -> bool:
        """True when a queued update signal belongs to a superseded action."""

        return self._update_shutdown or self._closing or (
            generation is not None and generation != self._update_generation
        )

    def _update_is_stale(self, release: ReleaseInfo) -> bool:
        """True when *release* is not newer than what is already selected.

        A slower check or an older cached record must never replace a newer
        release the user already picked (or a verified awaiting installer).
        """

        current = self.update_release
        if current is None:
            return False
        try:
            from .update import version_is_newer

            return not version_is_newer(release.version, current.version)
        except Exception:
            return release.version == current.version

    def _update_found(
        self, release: object, offer: object = None, generation: int | None = None
    ) -> None:
        if self._update_generation_guard(generation):
            # A newer selection, download, or shutdown superseded this result.
            self.update_check_worker = None
            return
        self.update_check_worker = None
        if getattr(self, "_update_fallback_state", "") == "active":
            # The consented fallback owns the bar; never replace it mid-download.
            return
        if release is None:
            if self.update_installer is not None:
                # Nothing newer exists, but a downloaded installer is still
                # actionable: keep its prompt instead of hiding the bar.
                return
            self.update_bar.hide()
            if self._manual_update_check:
                show_message(
                    self,
                    "Updates",
                    f"Clipper {__version__} is up to date.",
                )
            return
        assert isinstance(release, ReleaseInfo)
        if self._update_is_stale(release):
            return
        # Selecting a newer release replaces every field the previous release
        # owned. In-flight workers are rejected by their captured release
        # version, so a late download or stage can never bind itself here.
        self.update_release = release
        self.update_installer = None
        self.update_digest = ""
        self._view_release_only = False
        self._compact_archive = None
        self._compact_summary = {}
        self._compact_staged = {}
        self._update_intent = "download" if release.has_installer else "view"

        # A recognized failed/refused compact outcome for this exact release
        # keeps the ordinary full-installer path explicit: no compact offer, no
        # automatic download or install, and no silent retry.
        fallback_version = str(
            getattr(self, "_compact_outcome_fallback_version", "") or ""
        )
        if fallback_version:
            if release.version == fallback_version:
                self._show_compact_outcome_fallback(release)
                return
            if version_is_newer(release.version, fallback_version):
                self._clear_compact_outcome_fallback()

        # The check worker built the compact offer off the GUI thread. Only an
        # eligible signed offer may claim a smaller download; every other case
        # keeps the ordinary full-installer prompt.
        if not isinstance(offer, compact_offer.CompactOffer):
            offer = None
        elif offer.version != release.version:
            offer = None
        self.compact_offer = offer
        eligible = bool(
            offer is not None and offer.eligible and int(offer.download_bytes or 0) > 0
        )
        if eligible:
            self._update_intent = "compact_download"
            self.update_label.setText(
                f"{self.compact_offer.label()} \u00b7 you have {__version__}"
            )
            self.update_action.setText("Download update")
        elif release.has_installer:
            self.update_label.setText(
                f"Clipper {release.version} is available · you have {__version__}"
            )
            self.update_action.setText("Download update")
        else:
            self.update_label.setText(
                f"Clipper {release.version} is available · no installer in this release"
            )
            self.update_action.setText("View release")
        self.update_action.setToolTip("")
        self.update_action.setEnabled(True)
        self.update_bar.show()

    def _update_check_failed(
        self, message: str, generation: int | None = None
    ) -> None:
        if self._update_generation_guard(generation):
            self.update_check_worker = None
            return
        self.update_check_worker = None
        if not self._manual_update_check:
            return
        if self.update_installer is not None:
            # A downloaded update is still actionable; keep that prompt intact.
            return
        self.update_bar.hide()
        show_message(
            self,
            "Update check failed",
            message,
            kind="warning",
            detail="You can also download the latest release from GitHub.",
        )

    def _update_action_clicked(self) -> None:
        if self._update_shutdown:
            return
        release = self.update_release
        if self._view_release_only:
            self._view_release_only = False
            if release is not None:
                open_release_page(release)
            return
        if self._update_intent == "reverify":
            self._start_pending_verification(user_initiated=True)
            return
        if self._update_intent == "compact_download":
            self._download_compact(release)
            return
        if self._update_intent == "compact_install":
            self._install_compact(release)
            return
        if self.update_installer is not None:
            self._install_update()
            return
        if release is None:
            self.check_updates(manual=True)
            return
        if not release.has_installer:
            open_release_page(release)
            return
        self._download_update(release)

    def _download_update(self, release: ReleaseInfo) -> None:
        if self._update_shutdown:
            return
        if self.update_download_worker is not None and self.update_download_worker.isRunning():
            return
        self._update_generation += 1
        generation = self._update_generation
        self._update_intent = "download"
        self.update_label.setText(f"Downloading Clipper {release.version}…")
        self.update_action.setText("Downloading…")
        self.update_action.setEnabled(False)
        worker = UpdateDownloadWorker(release)
        worker.progress.connect(
            lambda done, total, ver=release.version: self._download_progress(
                done, total, ver
            )
        )
        worker.ready.connect(
            lambda path, digest, gen=generation, ver=release.version: (
                self._download_ready(path, digest, gen, ver)
            )
        )
        worker.failed.connect(
            lambda message, gen=generation, ver=release.version: self._download_failed(
                message, gen, ver
            )
        )
        worker.finished.connect(worker.deleteLater)
        self.update_download_worker = worker
        worker.start()

    def _download_compact(self, release: ReleaseInfo) -> None:
        """Download, verify, and stage the compact payload in one worker.

        Only reached when the offer was eligible, which already requires the
        feature switch, a trusted key, a provisioned runner, and signed
        checksums. Any failure falls back to the full-installer prompt without
        touching the install directory.
        """

        if self._update_shutdown:
            return
        if self.update_download_worker is not None and self.update_download_worker.isRunning():
            return
        offer = self.compact_offer
        if (
            not isinstance(offer, compact_offer.CompactOffer)
            or not offer.eligible
            or offer.version != release.version
        ):
            self._compact_failed(
                "the smaller update is no longer eligible", self._update_generation
            )
            return
        self._update_generation += 1
        generation = self._update_generation
        self.update_label.setText(f"Downloading Clipper {release.version}…")
        self.update_action.setText("Downloading…")
        self.update_action.setEnabled(False)
        self.update_action.setToolTip("")

        worker = CompactDownloadWorker(release)
        worker.progress.connect(
            lambda done, total, ver=release.version: self._download_progress(
                done, total, ver
            )
        )
        worker.status.connect(
            lambda text, gen=generation, ver=release.version: self._compact_status(
                text, gen, ver
            )
        )
        worker.ready.connect(
            lambda archive, summary, staged, gen=generation, ver=release.version: (
                self._compact_ready(archive, summary, staged, gen, ver)
            )
        )
        worker.failed.connect(
            lambda message, gen=generation, ver=release.version: self._compact_failed(
                message, gen, ver
            )
        )
        worker.finished.connect(worker.deleteLater)
        self.update_download_worker = worker
        worker.start()

    def _compact_status(
        self, text: str, generation: int | None = None, version: str | None = None
    ) -> None:
        if self._update_generation_guard(generation):
            return
        if (
            version is not None
            and self.update_release is not None
            and version != self.update_release.version
        ):
            return
        self.update_label.setText(text)
        self.update_action.setText("Preparing…")

    def _compact_ready(
        self,
        archive: str,
        summary: dict,
        staged: object,
        generation: int,
        version: str | None = None,
    ) -> None:
        if self._update_generation_guard(generation):
            return
        release = self.update_release
        if release is None or (version is not None and version != release.version):
            # A newer release replaced this one; drop the late result without
            # touching the offer the user is now looking at.
            return
        self.update_download_worker = None
        if not isinstance(staged, dict):
            self._compact_failed(
                "the smaller update could not be staged", generation
            )
            return
        staged_version = str(staged.get("version") or release.version)
        if staged_version != release.version:
            self._compact_failed(
                "the staged update does not match the offered release", generation
            )
            return
        if not staged.get("complete") or int(staged.get("verified_files") or 0) <= 0:
            self._compact_failed(
                "the smaller update staged no verified files", generation
            )
            return
        self._compact_archive = Path(archive)
        self._compact_summary = summary if isinstance(summary, dict) else {}
        self._compact_staged = staged
        self.update_label.setText(
            f"Clipper {release.version} is ready to install · "
            f"{int(staged.get('verified_files') or 0)} files verified"
        )
        self.update_action.setText("Restart and install")
        self.update_action.setToolTip("")
        self.update_action.setEnabled(True)
        self.update_bar.show()
        self._update_intent = "compact_install"

    def _compact_failed(
        self, message: str, generation: int, version: str | None = None
    ) -> None:
        if self._update_generation_guard(generation):
            return
        release = self.update_release
        if (
            version is not None
            and release is not None
            and version != release.version
        ):
            # The failure belongs to a release the user already moved past.
            return
        self.update_download_worker = None
        # A compact attempt must never leave a stale stage or a dead end: clear
        # everything the install action could use, then restore the ordinary
        # full-installer prompt.
        self._compact_archive = None
        self._compact_summary = {}
        self._compact_staged = {}
        self.compact_offer = None
        reason = str(message or "").strip() or "the smaller update is unavailable"
        if release is None or not release.has_installer:
            self._view_release_only = True
            self._update_intent = "view"
            self.update_label.setText("Update download failed")
            self.update_action.setText("View release")
            self.update_action.setEnabled(True)
            self.update_action.setToolTip(reason)
            self.update_bar.show()
            return
        self._view_release_only = False
        self._update_intent = "download"
        self.update_label.setText(
            f"Clipper {release.version} is available · smaller update unavailable"
        )
        self.update_action.setText("Download update")
        self.update_action.setToolTip(reason)
        self.update_action.setEnabled(True)
        self.update_bar.show()

    def _download_progress(
        self, done: int, total: int, version: str | None = None
    ) -> None:
        release = self.update_release
        if (
            version is not None
            and release is not None
            and version != release.version
        ):
            return
        label = f"Clipper {release.version}" if release else "update"
        if total > 0:
            percent = min(100, int(done * 100 / total))
            self.update_label.setText(
                f"Downloading {label}… {percent}% "
                f"({done / (1024 * 1024):.0f} of {total / (1024 * 1024):.0f} MB)"
            )
        else:
            self.update_label.setText(f"Downloading {label}… {done / (1024 * 1024):.0f} MB")

    def _download_ready(
        self,
        path: str,
        digest: str = "",
        generation: int | None = None,
        version: str | None = None,
    ) -> None:
        if self._update_generation_guard(generation):
            return
        release = self.update_release
        if (
            version is not None
            and release is not None
            and version != release.version
        ):
            # A newer release replaced this download before it finished.
            return
        self.update_download_worker = None
        self.update_installer = Path(path)
        self.update_digest = str(digest or "")
        self._view_release_only = False
        self._update_intent = "install"
        version_label = release.version if release else ""
        if release is not None and not self._diagnostic:
            try:
                # download_installer already recorded this file as a fresh,
                # signed-checksum-verified download, so saving it again here
                # must not pass new_download: that would reset the retry budget
                # a second time and could re-arm automatic installation.
                save_pending_update(release, path, verified=True)
            except (UpdateError, OSError):
                pass
        self.update_label.setText(
            f"Update ready · Clipper {version_label} downloaded, "
            + ("signature and SHA-256 verified" if signature_enforced() else "SHA-256 verified")
        )
        self.update_action.setText("Restart and install")
        self.update_action.setToolTip("")
        self.update_action.setEnabled(True)
        self.update_bar.show()

    def _download_failed(
        self,
        message: str,
        generation: int | None = None,
        version: str | None = None,
    ) -> None:
        if self._update_generation_guard(generation):
            return
        release = self.update_release
        if (
            version is not None
            and release is not None
            and version != release.version
        ):
            # A failure from a release the user already moved past is not news.
            return
        self.update_download_worker = None
        self._update_intent = "download"
        self.update_label.setText("Update download failed")
        self.update_action.setText("Retry")
        self.update_action.setEnabled(True)
        self.update_action.setToolTip(message)
        show_message(
            self,
            "Download failed",
            message,
            kind="warning",
            detail="You can download the release manually from GitHub.",
        )

    def _update_later(self) -> None:
        # Both the fresh-download path and the verification path already saved
        # this artifact as pending with its trusted digest. Hiding the banner
        # must not re-hash the installer on the GUI thread or reset the retry
        # budget, so it is a pure UI action.
        self.update_bar.hide()

    # ---------------------------------------------- compact apply outcomes
    def _compact_outcome_ack(self) -> str:
        """The outcome signature this install has already shown once."""

        try:
            settings = getattr(self, "qsettings", None)
            if settings is not None:
                return str(settings.value("compact_outcome_ack", "") or "")
        except Exception:  # noqa: BLE001 - settings are best effort
            pass
        return str(getattr(self, "_compact_outcome_ack_value", "") or "")

    def _ack_compact_outcome(self, signature: str) -> None:
        """Remember one surfaced attempt without ever writing update state."""

        self._compact_outcome_ack_value = signature
        try:
            settings = getattr(self, "qsettings", None)
            if settings is not None:
                settings.setValue("compact_outcome_ack", signature)
        except Exception:  # noqa: BLE001 - settings are best effort
            pass

    def _set_compact_outcome_fallback(self, version: str, message: str) -> None:
        """Persist an explicit full-installer route for one failed version."""

        self._compact_outcome_fallback_version = version
        self._compact_outcome_message = message
        try:
            settings = getattr(self, "qsettings", None)
            if settings is not None:
                settings.setValue("compact_outcome_fallback_version", version)
                settings.setValue("compact_outcome_fallback_message", message)
        except Exception:  # noqa: BLE001 - settings are best effort
            pass

    def _clear_compact_outcome_fallback(self) -> None:
        self._compact_outcome_fallback_version = ""
        self._compact_outcome_message = ""
        try:
            settings = getattr(self, "qsettings", None)
            if settings is not None:
                settings.setValue("compact_outcome_fallback_version", "")
                settings.setValue("compact_outcome_fallback_message", "")
        except Exception:  # noqa: BLE001 - settings are best effort
            pass

    def _recognize_compact_outcome(self, outcome: object) -> dict | None:
        """Validate one runner-written outcome, or return ``None``.

        The reader already filters foreign and corrupt files. This stricter
        layer rejects incomplete or contradictory records so only a plain,
        internally consistent result can steer the UI. Raw ``detail`` text is
        deliberately not carried forward: it may contain an exception name or a
        local path and must never be shown.
        """

        if not isinstance(outcome, dict):
            return None
        if outcome.get("schema") != getattr(compact_offer, "OUTCOME_SCHEMA", 1):
            return None
        if outcome.get("kind") != getattr(
            compact_offer, "OUTCOME_KIND", "compact-apply-outcome"
        ):
            return None
        version = str(outcome.get("version") or "").strip()
        if not re.fullmatch(r"\d+(?:\.\d+){1,3}", version):
            return None
        status = str(outcome.get("status") or "").strip().lower()
        if status not in {"applied", "failed", "refused"}:
            return None
        applied = outcome.get("applied")
        if not isinstance(applied, bool):
            return None
        if applied != (status == "applied"):
            return None
        relaunched = outcome.get("relaunched")
        if not isinstance(relaunched, bool):
            return None
        try:
            recorded_at = float(outcome.get("recorded_at"))
        except (TypeError, ValueError):
            return None
        if recorded_at <= 0:
            return None
        result = {
            "version": version,
            "status": status,
            "relaunched": relaunched,
            "recorded_at": recorded_at,
            "signature": f"{version}|{recorded_at:.6f}|{status}",
        }
        # New launchers additionally prove which consent record this outcome
        # belongs to and what the live install looks like afterwards. A missing
        # or incomplete block stays a legacy outcome: it can only use the manual
        # full-installer prompt.
        correlation = compact_offer.outcome_correlation(outcome)
        if correlation is not None:
            result["correlation"] = correlation
        return result

    def _compact_outcome_fallback_text(self, version: str, status: str) -> str:
        if status == "refused":
            return (
                f"The smaller update to Clipper {version} was refused during "
                "installation."
            )
        return f"The smaller update to Clipper {version} could not be installed."

    def _show_compact_outcome_fallback(self, release: ReleaseInfo) -> None:
        """Offer the same release through the normal full-installer path.

        This only paints an explicit prompt. It never downloads, launches, or
        retries anything; the user must click, and that path still verifies the
        signed checksums before an installer can run.
        """

        self.compact_offer = None
        self._compact_archive = None
        self._compact_summary = {}
        self._compact_staged = {}
        self._view_release_only = False
        message = str(getattr(self, "_compact_outcome_message", "") or "")
        if release.has_installer:
            self._update_intent = "download"
            self.update_label.setText(
                f"Clipper {release.version} is available \u00b7 "
                "the smaller update could not be installed"
            )
            self.update_action.setText("Download update")
        else:
            self._update_intent = "view"
            self._view_release_only = True
            self.update_label.setText(
                f"Clipper {release.version} is available \u00b7 "
                "the smaller update could not be installed and this release "
                "has no installer"
            )
            self.update_action.setText("View release")
        self.update_action.setToolTip(message)
        self.update_action.setEnabled(True)
        self.update_bar.show()

    def _surface_compact_outcome(self) -> None:
        """Read one durable runner outcome on a normal relaunch and route it once.

        The runner records a per-release result after a detached apply. A
        failed/refused attempt for a still-pending newer version becomes an
        explicit full-installer prompt; a successful attempt clears any fallback.

        For a new launcher the outcome also names the exact consent record it
        belongs to and what the live install looks like afterwards. When that
        attempt is proved not to have disturbed the signed base install, the app
        automatically downloads and runs the ordinary signed full installer once,
        before falling back to the manual prompt. Every unproven, unresolved,
        stale or busy case keeps the existing manual route; nothing runs twice.
        """

        if self._diagnostic or self._update_shutdown or self._closing:
            return
        if self.update_installer is not None:
            return
        if self._update_intent in {"compact_install", "install", "fallback"}:
            return
        if getattr(self, "_update_fallback_state", ""):
            return
        if (
            self.update_download_worker is not None
            and self.update_download_worker.isRunning()
        ):
            return
        generation = self._update_generation
        try:
            outcome = compact_offer.latest_apply_outcome()
        except Exception:  # noqa: BLE001 - a bad outcome never blocks startup
            return
        if self._update_generation_guard(generation):
            return
        result = self._recognize_compact_outcome(outcome)
        if result is None:
            return
        version = str(result["version"])
        status = str(result["status"])
        signature = str(result["signature"])
        acknowledged = signature == self._compact_outcome_ack()
        correlation = result.get("correlation")
        if (
            isinstance(correlation, dict)
            and status in {"failed", "refused"}
            and version_is_newer(version, __version__)
        ):
            decision, attempt = self._automatic_fallback_decision(correlation)
            if decision.automatic:
                # Claim the consent before anything else. The atomic rename is
                # the only guard against a second launch starting Setup too.
                if compact_offer.consume_fallback_attempt(attempt):
                    self._ack_compact_outcome(signature)
                    self._start_automatic_fallback(attempt or {}, result)
                    return
                if not compact_offer.fallback_attempt_pending(attempt):
                    # Another launch already claimed this exact attempt; it owns
                    # the one allowed Setup and this window must not offer a
                    # second one for the same consent.
                    return
            elif decision.reason == "setup-interrupted":
                # A durable automatic-Setup marker exists. Compact and automatic
                # work stay paused; the full installer is the deliberate recovery
                # path, with the usual caution if that earlier Setup still runs.
                compact_offer.consume_fallback_attempt(attempt)
                message = (
                    "An automatic update was interrupted. Smaller updates are "
                    "paused until support reconciles the install; let any running "
                    "Setup finish (or close it), then download the full installer "
                    "to repair Clipper."
                )
                self._set_compact_outcome_fallback(version, message)
                release = self.update_release
                if isinstance(release, ReleaseInfo) and release.has_installer:
                    self._view_release_only = False
                    self._update_intent = "download"
                    self.update_action.setText("Download update")
                else:
                    self._view_release_only = True
                    self._update_intent = "view"
                    self.update_action.setText("View release")
                self.update_label.setText(
                    f"Clipper {version}: an automatic update was interrupted \u00b7 "
                    "smaller updates are paused"
                )
                self.update_action.setToolTip(message)
                self.update_action.setEnabled(True)
                self.update_bar.show()
                if not acknowledged:
                    self.status.setText(f"Update: {message}")
                    self._ack_compact_outcome(signature)
                return
            elif decision.reason in {"busy", "recovery-pending", "lock-unavailable"}:
                # Never force Setup over a live transaction or a running job; the
                # ordinary manual prompt stays available and the fresh consent can
                # still be used by a later launch.
                self._set_compact_outcome_fallback(
                    version, self._compact_outcome_fallback_text(version, status)
                )
                release = self.update_release
                if isinstance(release, ReleaseInfo) and release.version == version:
                    self._show_compact_outcome_fallback(release)
                if not acknowledged:
                    self.status.setText(
                        f"Update: {self._compact_outcome_fallback_text(version, status)} "
                        "The full installer is available."
                    )
                    self._ack_compact_outcome(signature)
                if (
                    decision.reason == "busy"
                    and not getattr(self, "_compact_outcome_retry_done", False)
                ):
                    # The launcher may still be finishing its own write. Re-read
                    # once after it has had time to release the transaction lock;
                    # this re-proves the lock, it does not assume elapsed time.
                    self._compact_outcome_retry_done = True
                    QTimer.singleShot(1500, self._surface_compact_outcome)
                return
            else:
                # Terminal for the automatic route: spend the consent so a later
                # launch can never silently retry it.
                compact_offer.consume_fallback_attempt(attempt)
        if status == "applied":
            # The new tree is live or the attempt is not this install's target:
            # never fall back to replacing it with the old full installer.
            self._clear_compact_outcome_fallback()
            if version != __version__:
                self._ack_compact_outcome(signature)
                return
            if result["relaunched"]:
                self._ack_compact_outcome(signature)
                return
            if acknowledged:
                return
            message = (
                f"Clipper {version} is installed, but it could not restart "
                "automatically. Start Clipper again."
            )
            self.status.setText(f"Update: {message}")
            show_message(
                self,
                "Update installed",
                message,
                kind="info",
            )
            self._ack_compact_outcome(signature)
            return
        # failed/refused: only a still-pending newer release is actionable.
        if not version_is_newer(version, __version__):
            if getattr(self, "_compact_outcome_fallback_version", "") == version:
                self._clear_compact_outcome_fallback()
            self._ack_compact_outcome(signature)
            return
        message = self._compact_outcome_fallback_text(version, status)
        self._set_compact_outcome_fallback(version, message)
        release = self.update_release
        if isinstance(release, ReleaseInfo):
            if release.version == version:
                self._show_compact_outcome_fallback(release)
            elif version_is_newer(release.version, version):
                # The failed release is already superseded on screen; do not
                # carry a stale full-installer fallback into the newer offer.
                self._clear_compact_outcome_fallback()
        if acknowledged:
            return
        self.status.setText(f"Update: {message} The full installer is available.")
        self._ack_compact_outcome(signature)

    # ------------------------------------------- automatic signed full fallback
    def _automatic_fallback_decision(self, correlation: dict):
        """Prove one outcome may run the full installer, and return its consent.

        Local facts come first: the app must be the installed build, no other
        update may be selected or downloading, no job may be running (an
        automatic close would cancel it), and the transaction root must be
        settled with no journal and no lock holder. Only then is the pure
        consent/outcome match evaluated.
        """

        attempt: dict | None = None
        try:
            attempt = compact_offer.find_fallback_attempt(
                str(correlation.get("attempt_id") or "")
            )
        except Exception:  # noqa: BLE001 - a bad record means no consent
            attempt = None
        if not is_installed_build():
            return compact_offer.FallbackDecision(False, "not-installed"), attempt
        if self.update_installer is not None:
            # A previously downloaded installer was not part of this consent;
            # never impose its launch on the user.
            return compact_offer.FallbackDecision(False, "already-downloaded"), attempt
        if self._busy():
            return compact_offer.FallbackDecision(False, "busy"), attempt
        if (
            self.pending_verify_worker is not None
            and self.pending_verify_worker.isRunning()
        ):
            return compact_offer.FallbackDecision(False, "busy"), attempt
        if (
            self.update_check_worker is not None
            and self.update_check_worker.isRunning()
        ):
            return compact_offer.FallbackDecision(False, "busy"), attempt
        try:
            settled, settle_reason = compact_offer.transaction_settled()
        except Exception:  # noqa: BLE001 - uncertainty is never "settled"
            settled, settle_reason = False, "lock-unavailable"
        if not settled:
            return compact_offer.FallbackDecision(False, settle_reason), attempt
        proof = None
        try:
            proof = installed_release_proof()
        except Exception:  # noqa: BLE001 - no proof means no automatic install
            proof = None
        install_root, installed_version = proof if proof else (None, None)
        decision = compact_offer.fallback_decision(
            attempt,
            correlation,
            now=time.time(),
            installed_version=installed_version,
            install_root=install_root,
        )
        return decision, attempt

    def _start_automatic_fallback(self, attempt: dict, result: dict) -> None:
        """Run the consent-bound full-installer download, with visible progress.

        The dialog bar is the normal, prominent surface for the second attempt:
        it names the failed smaller update, shows the download, then hands off to
        Setup's own window. The consent record was already consumed.
        """

        version = str(result.get("version") or attempt.get("version") or "")
        correlation = result.get("correlation")
        if not isinstance(correlation, dict):
            self._fallback_failed(
                "the approved update could not be matched to this install",
                self._update_generation,
                version,
            )
            return
        self._update_generation += 1
        generation = self._update_generation
        self._update_fallback_state = "active"
        self._fallback_attempt = attempt
        self._compact_archive = None
        self._compact_summary = {}
        self._compact_staged = {}
        self.compact_offer = None
        self.update_installer = None
        self.update_digest = ""
        self._view_release_only = False
        self._update_intent = "fallback"
        self.update_label.setText(
            f"Clipper {version}: the smaller update did not apply \u00b7 "
            "verifying the signed base\u2026"
        )
        self.update_action.setText("Verifying\u2026")
        self.update_action.setToolTip("")
        self.update_action.setEnabled(False)
        self.status.setText(
            "Update: the smaller update did not apply; verifying the signed "
            "base before the full installer."
        )
        self.update_bar.show()

        worker = AutomaticFallbackWorker(
            attempt=attempt, correlation=correlation, generation=generation
        )
        worker.progress.connect(
            lambda done, total, gen=generation, ver=version: (
                self._fallback_progress(done, total, gen, ver)
            )
        )
        worker.resolved.connect(
            lambda payload, gen=generation: self._fallback_resolved(payload, gen)
        )
        worker.ready.connect(
            lambda payload, gen=generation: self._fallback_ready(payload, gen)
        )
        worker.failed.connect(
            lambda message, gen=generation, ver=version: self._fallback_failed(
                message, gen, ver
            )
        )
        worker.finished.connect(worker.deleteLater)
        self.update_download_worker = worker
        worker.start()

    def _fallback_resolved(
        self, payload: object, generation: int | None = None
    ) -> None:
        if self._update_generation_guard(generation):
            return
        data = payload if isinstance(payload, dict) else {}
        release = data.get("release")
        if not isinstance(release, ReleaseInfo):
            return
        if release.version != str(self._fallback_attempt.get("version") or ""):
            return
        # Binding the exact consented release also stops the routine update check
        # from replacing this bar while the fallback is still downloading.
        self.update_release = release
        self.update_label.setText(
            f"Clipper {release.version}: the smaller update did not apply \u00b7 "
            "downloading the full update\u2026"
        )

    def _fallback_progress(
        self,
        done: int,
        total: int,
        generation: int | None = None,
        version: str = "",
    ) -> None:
        if self._update_generation_guard(generation):
            return
        prefix = (
            f"Downloading the full Clipper {version} update"
            if version
            else "Downloading the full update"
        )
        if total > 0:
            percent = min(100, int(done * 100 / total))
            self.update_label.setText(
                f"{prefix}\u2026 {percent}% "
                f"({done / (1024 * 1024):.0f} of {total / (1024 * 1024):.0f} MB)"
            )
        else:
            self.update_label.setText(
                f"{prefix}\u2026 {done / (1024 * 1024):.0f} MB"
            )

    def _fallback_ready(self, payload: object, generation: int | None = None) -> None:
        if self._update_generation_guard(generation):
            return
        self.update_download_worker = None
        self._update_fallback_state = ""
        data = payload if isinstance(payload, dict) else {}
        release = data.get("release")
        installer = data.get("installer")
        digest = str(data.get("digest") or "").lower()
        proof = data.get("proof")
        consented = str(self._fallback_attempt.get("version") or "")
        if (
            not isinstance(release, ReleaseInfo)
            or not release.has_installer
            or not isinstance(installer, str)
            or not installer
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not isinstance(proof, dict)
        ):
            self._fallback_failed(
                "the full installer could not be prepared", generation, consented
            )
            return
        if consented and release.version != consented:
            self._fallback_failed(
                "the downloaded full release did not match the consented update",
                generation,
                consented,
            )
            return
        # The GUI must not hand off anything the worker did not prove for this
        # exact consent record. These are cheap equality checks; the heavy proof
        # already ran in the worker, and the helper repeats identity under its
        # transaction lock.
        approval = {
            "version": consented,
            "envelope_sha256": str(
                self._fallback_attempt.get("envelope_digest") or ""
            ),
            "base_version": str(self._fallback_attempt.get("base_version") or ""),
            "install_root": str(self._fallback_attempt.get("install_root") or ""),
            "installer_sha256": digest,
            "setup_interlock_protocol": "1",
        }
        if (
            str(proof.get("target_version") or "") != approval["version"]
            or str(proof.get("envelope_sha256") or "").lower()
            != approval["envelope_sha256"].lower()
            or str(proof.get("base_version") or "") != approval["base_version"]
            or str(proof.get("install_root") or "") != approval["install_root"]
            or str(proof.get("installer_sha256") or "").lower()
            != approval["installer_sha256"]
            or str(proof.get("setup_interlock_protocol") or "")
            != approval["setup_interlock_protocol"]
            or not re.fullmatch(
                r"[0-9a-f]{64}", str(proof.get("target_manifest_sha256") or "")
            )
        ):
            self._fallback_failed(
                "the approved update could not be re-confirmed before install",
                generation,
                consented,
            )
            return
        current = self.update_release
        if isinstance(current, ReleaseInfo) and version_is_newer(
            current.version, release.version
        ):
            # A newer offer appeared while the older fallback downloaded: never
            # run an installer the current UI no longer represents.
            self._fallback_failed(
                "a newer release replaced this update before the fallback started",
                generation,
                release.version,
            )
            return
        self.update_release = release
        self.update_installer = Path(installer)
        self.update_digest = digest
        self._launch_fallback_installer(
            release, Path(installer), generation, interlock=proof
        )

    def _launch_fallback_installer(
        self,
        release: ReleaseInfo,
        installer: Path,
        generation: int | None = None,
        *,
        interlock: dict | None = None,
    ) -> bool:
        """Hand the verified full installer to Setup with its normal handoff.

        *interlock* is the proven envelope/base identity. ``launch_installer``
        validates its paths and passes it to the helper, which takes the shared
        transaction byte lock, revalidates identity, writes the durable marker and
        UTF-16LE Setup claim, releases the lock, then starts Setup with
        ``/CLIPPERCLAIM``.
        """

        try:
            launch_installer(
                installer,
                wait_pid=os.getpid(),
                relaunch=True,
                release=release,
                automatic=False,
                progress=True,
                interlock=interlock,
            )
        except UpdateError as exc:
            self.update_installer = None
            self.update_digest = ""
            self._fallback_failed(str(exc), generation, release.version)
            return False
        self._update_fallback_state = "active"
        self.update_label.setText(f"Installing Clipper {release.version}\u2026")
        if installer_progress_supported(installer):
            self.status.setText(
                "Update: the smaller update did not apply. Setup is installing "
                "the full signed update in its own window and reopens Clipper "
                "when it finishes."
            )
        else:
            self.status.setText(
                "Update: the smaller update did not apply. Clipper closes while "
                "Setup installs the full update and reopens when it finishes."
            )
        self.update_action.setEnabled(False)
        self._update_shutdown = True
        QTimer.singleShot(1200, self.close)
        return True

    def _fallback_failed(
        self,
        message: str,
        generation: int | None = None,
        version: str = "",
    ) -> None:
        """Paint the terminal full-installer failure and keep it visible.

        The automatic attempt is spent; the user gets an explicit manual action
        and a dialog, never a stale "smaller update" note that hides the failure.
        """

        if self._update_generation_guard(generation):
            return
        self.update_download_worker = None
        self._update_fallback_state = "failed"
        self._update_generation += 1
        release = self.update_release
        label_version = (
            version
            or (release.version if isinstance(release, ReleaseInfo) else "")
            or str(self._fallback_attempt.get("version") or "")
        )
        reason = str(message or "").strip() or "the full update could not be started"
        if label_version:
            terminal = (
                f"The smaller update to Clipper {label_version} did not apply, "
                "and the full update did not start. Download the full installer "
                "to update."
            )
        else:
            terminal = (
                "The update did not install. Download the full installer to update."
            )
        self.update_installer = None
        self.update_digest = ""
        can_download = isinstance(release, ReleaseInfo) and release.has_installer
        self._view_release_only = not can_download
        self._update_intent = "download" if can_download else "view"
        self.update_label.setText(terminal)
        self.update_action.setText(
            "Download update" if can_download else "View release"
        )
        self.update_action.setToolTip(reason)
        self.update_action.setEnabled(True)
        self.update_bar.show()
        self.status.setText(f"Update: {terminal}")
        if label_version:
            self._set_compact_outcome_fallback(label_version, terminal)
        show_message(
            self,
            "Update not installed",
            terminal,
            kind="warning",
            detail=reason,
        )

    def _resume_pending_update(self) -> None:
        """Start one background pass over a cached update, then offer it.

        All local record reading (which hashes the installer) and all network
        verification happen inside :class:`PendingVerifyWorker`; the GUI only
        paints a progress state. A missing record leaves the window untouched.

        A resumed update is never installed on launch. Verification only
        produces the "Restart and install" prompt, which waits for an explicit
        click, matching what README and docs/PUBLISHING.md promise.
        """

        if self._diagnostic or self._update_shutdown or self._closing:
            return
        if getattr(self, "_update_fallback_state", ""):
            # A fallback download or its terminal result owns the bar this
            # launch; a cached pending record must not replace it.
            return
        if (
            self.update_installer is not None
            or self._update_intent == "install"
            or (
                self.update_download_worker is not None
                and self.update_download_worker.isRunning()
            )
        ):
            # A current-session download or selected install wins over a cached
            # pending record; never override it with a stale startup result.
            return
        self._start_pending_verification(user_initiated=False)

    def _show_pending_source_notice(self, release: ReleaseInfo) -> None:
        self.update_release = release
        self.update_installer = None
        self._view_release_only = True
        self._update_intent = "view"
        self.update_label.setText(
            f"Clipper {release.version} is downloaded and ready. This source or "
            "portable copy cannot replace itself; open the release page."
        )
        self.update_action.setText("View release")
        self.update_action.setToolTip("")
        self.update_action.setEnabled(True)
        self.update_bar.show()

    def _start_pending_verification(self, *, user_initiated: bool) -> None:
        """Start the worker pass; it owns the single local record read.

        *user_initiated* only chooses whether the pass paints progress. The
        startup pass stays silent so a missing record never flashes a banner
        over a normal launch, and no pass ever installs by itself.
        """

        if self._update_shutdown or self._closing:
            return
        if (
            self.pending_verify_worker is not None
            and self.pending_verify_worker.isRunning()
        ):
            return
        self._update_intent = "pending"
        self._update_generation += 1
        generation = self._update_generation
        self._update_pending_token += 1
        token = self._update_pending_token
        if user_initiated:
            self.update_label.setText("Checking the downloaded update…")
            self.update_action.setText("Verifying…")
            self.update_action.setEnabled(False)
            self.update_action.setToolTip("")
            self.update_bar.show()
        worker = PendingVerifyWorker(generation=generation, token=token)
        worker.finished_with.connect(
            lambda payload, gen=generation, tok=token: self._pending_verified(
                payload, gen, tok
            )
        )
        worker.finished.connect(
            lambda current=worker: self._pending_worker_finished(current)
        )
        self.pending_verify_worker = worker
        worker.start()

    def _pending_worker_finished(self, worker=None) -> None:
        # The built-in finished signal fires after run() returns, so this is the
        # one safe place to drop the last reference and let Qt delete the thread.
        # Never clear a newer worker that replaced this one.
        if worker is not None and worker is not self.pending_verify_worker:
            worker.deleteLater()
            return
        current = self.pending_verify_worker
        if current is not None:
            current.deleteLater()
            self.pending_verify_worker = None

    def _pending_verified(
        self, payload: object, generation: int | None = None, token: int | None = None
    ) -> None:
        # Never act on a result from a superseded pass, a closing window, or the
        # worker a newer selection already replaced.
        if not isinstance(payload, dict):
            return
        if self._update_generation_guard(generation):
            return
        if token is not None and token != self._update_pending_token:
            return
        kind = str(payload.get("kind") or "")
        message = str(payload.get("message") or "").strip()
        release = payload.get("release")
        installer = payload.get("installer")
        if kind == "none":
            # No cached update: leave the window exactly as it was.
            self._update_intent = ""
            self.update_action.setText("")
            self.update_action.setEnabled(True)
            self.update_bar.hide()
            return
        if not isinstance(release, ReleaseInfo):
            return
        if kind == "portable":
            # Source/portable copies cannot replace themselves. Do not keep the
            # cached path on the launch field at all; only a release-page view.
            self._show_pending_source_notice(release)
            return
        if kind == "verified":
            self.update_release = release
            if isinstance(installer, Path):
                self.update_installer = installer
            self.update_digest = str(payload.get("digest") or "")
            if not self.update_digest:
                # Cannot launch trusted bytes: keep it manual-only, and let the
                # next click re-run verification instead of a fake install.
                self._show_pending_unconfirmed(
                    release, "The installer could not be confirmed for this session."
                )
                return
            if not bool(payload.get("manual_allowed", True)):
                self.update_installer = None
                self._view_release_only = True
                self._update_intent = "view"
                self.update_label.setText(
                    f"Clipper {release.version} could not be confirmed. Open the "
                    "release page to download it again."
                )
                self.update_action.setText("View release")
                self.update_action.setToolTip(message or "")
                self.update_action.setEnabled(True)
                self.update_bar.show()
                return
            # Verified. This only ever offers the install; verification never
            # starts it, so a resumed update waits for an explicit click.
            self._show_pending_manual(release, str(payload.get("reason") or ""))
            return
        if kind == "transient":
            # Keep the cached download for a retry, but never expose it as a
            # launchable verified path.
            self.update_release = release
            self.update_installer = None
            self.update_digest = ""
            self._update_intent = "reverify"
            self.update_label.setText(
                f"Clipper {release.version} is downloaded, but it could not be "
                "verified yet. Retry verification or open the release page."
            )
            self.update_action.setText("Retry verification")
            self.update_action.setToolTip(message or "Could not reach GitHub.")
            self.update_action.setEnabled(True)
            self.update_bar.show()
            return
        # Definitive failure: never expose an untrusted installer path.
        self.update_installer = None
        self.update_digest = ""
        self._update_intent = "download"
        self._view_release_only = False
        self.update_release = release
        self.update_label.setText(
            f"The cached Clipper {release.version} download could not be trusted. "
            "Download it again or open the release page."
        )
        self.update_action.setText(
            "Download update" if release.has_installer else "View release"
        )
        self.update_action.setToolTip(message or "")
        self.update_action.setEnabled(True)
        self.update_bar.show()

    def _show_pending_unconfirmed(self, release: ReleaseInfo, reason: str) -> None:
        self.update_release = release
        self.update_installer = None
        self.update_digest = ""
        self._update_intent = "reverify"
        self.update_label.setText(
            f"Clipper {release.version} is downloaded, but it is not confirmed yet."
        )
        self.update_action.setText("Retry verification")
        self.update_action.setToolTip(reason)
        self.update_action.setEnabled(True)
        self.update_bar.show()

    def _show_pending_manual(self, release: ReleaseInfo, reason: str = "") -> None:
        self._update_intent = "install"
        self._update_reason = reason
        if reason:
            # Primary reason and the exact blocked folder belong on the bar
            # itself, not only in the footer or a tooltip, so the retry action
            # is readable where it is offered.
            self.update_label.setText(
                f"Clipper {release.version} did not install. {reason}"
            )
        else:
            self.update_label.setText(
                f"Clipper {release.version} is downloaded and ready to install."
            )
        self.update_action.setText("Restart and install")
        self.update_action.setToolTip(reason or "")
        self.update_action.setEnabled(True)
        self.update_bar.show()
        if reason:
            # Persistent, visible reason: no auto-close and no retry loop.
            self.status.setText(f"Update: {reason}")

    def _install_update(self) -> None:
        """Install the verified update after an explicit click.

        There is deliberately no automatic variant: a downloaded update is only
        ever applied because the user pressed **Restart and install**, on this
        launch or any later one. Trust still comes from
        :func:`clipper.update.launch_installer`, which re-hashes the bytes and
        re-checks the digest the helper itself re-verifies before running it.
        """

        release = self.update_release
        installer = self.update_installer
        if release is None or installer is None:
            return
        if self._update_shutdown:
            return
        digest = self.update_digest or (verified_installer_digest(installer) or "")
        if not digest:
            # No in-process trust record: never launch unverified bytes.
            self.update_label.setText("This update needs verification first")
            if is_installed_build():
                self.update_action.setText("Verify update")
                self._update_intent = "reverify"
            else:
                self.update_action.setText("View release")
                self._view_release_only = True
            self.update_action.setEnabled(True)
            self.update_bar.show()
            return
        if not is_installed_build():
            show_message(
                self,
                "Install update",
                "This copy is not running from the installed Windows build, so "
                "Clipper will open the release page instead of replacing it.",
            )
            open_release_page(release)
            return
        self.update_digest = digest
        if self._busy():
            if not ask_confirm(
                self,
                "Restart and install?",
                "A job is still running. Clipper will cancel it, quit, and then "
                "install the update.",
                confirm="Restart and install",
                kind="warning",
            ):
                self._show_pending_manual(release, self._update_reason)
                return
        try:
            launch_installer(
                installer,
                wait_pid=os.getpid(),
                relaunch=True,
                release=release,
                automatic=False,
                progress=True,
            )
        except UpdateError as exc:
            reason = str(exc).strip() or "Could not start the installer."
            self.update_label.setText("The update could not be started")
            self.update_action.setText("Restart and install")
            self.update_action.setToolTip(reason)
            self.update_action.setEnabled(True)
            self.update_bar.show()
            self.status.setText(f"Update: {reason}")
            show_message(
                self,
                "Could not start installer",
                reason,
                kind="warning",
            )
            return
        # Setup may show its own native progress window and reopens Clipper when
        # it finishes or explains a refusal; this line stays up until the app
        # quits. Only promise Setup's window for a build that has the attended
        # mode, and never claim the target version before the install succeeds.
        self.update_label.setText(f"Installing Clipper {release.version}…")
        if installer_progress_supported(installer):
            self.status.setText(
                "Update: Setup continues in its own window and reopens Clipper "
                "when it finishes."
            )
        else:
            self.status.setText(
                "Update: Clipper closes while Setup installs and reopens when it "
                "finishes."
            )
        self.update_action.setEnabled(False)
        self._update_shutdown = True
        QTimer.singleShot(1200, self.close)

    def _install_compact(self, release: ReleaseInfo) -> None:
        """Explicit Restart and install for a staged compact update.

        The app never replaces its own directory. It confirms the user's intent,
        then asks the independently provisioned runner to apply the staged tree
        after this process exits. The runner re-verifies with its pinned keys,
        waits for this PID, and swaps with a journaled rollback path that the
        separate `recover` entry can complete even if this app never returns.

        Before the handoff the app records one attempt id + the exact signed
        envelope digest it staged, and passes the optional ``--attempt-id`` and
        ``--progress`` flags only when the launcher advertises them. That is the
        only consent that can later arm the automatic signed full-installer
        fallback; an older launcher keeps the exact old handoff.
        """

        if self._update_shutdown:
            return
        staged = getattr(self, "_compact_staged", None)
        if (
            not isinstance(staged, dict)
            or not staged.get("complete")
            or int(staged.get("verified_files") or 0) <= 0
        ):
            self._compact_failed(
                "no verified staged compact update is ready", self._update_generation
            )
            return
        if self._busy():
            if not ask_confirm(
                self,
                "Restart and install?",
                "A job is still running. Clipper will cancel it, quit, and then "
                "install the update.",
                confirm="Restart and install",
                kind="warning",
            ):
                return
        try:
            handoff = compact_offer.hand_off_to_runner(
                compact_offer.update._local_install_root(), wait_pid=os.getpid()
            )
        except Exception as exc:  # noqa: BLE001 - any failure means full fallback
            reason = str(exc).strip() or "The update runner is unavailable."
            self._compact_failed(reason, self._update_generation)
            self.status.setText(f"Update: {reason}")
            return

        capabilities = frozenset(
            str(item).strip().lower().replace("_", "-")
            for item in (staged.get("launcher_capabilities") or ())
            if str(item).strip()
        )
        launcher_dir = Path(str(handoff["runner"])).parent
        command = [
            handoff["runner"],
            "--config", handoff["config"],
            "--json", "apply",
            "--wait-pid", str(handoff["wait_pid"]),
            "--relaunch",
        ]
        attempt_id = ""
        if compact_offer.LAUNCHER_FALLBACK_CAPABILITIES <= capabilities:
            envelope_digest = str(staged.get("envelope_digest") or "")
            candidate = compact_offer.new_attempt_id()
            install_root = str(
                handoff.get("install_root")
                or compact_offer.update._local_install_root()
                or ""
            )
            transaction_root = str(
                handoff.get("transaction_root")
                or compact_offer.update._default_state_root()
            )
            record = compact_offer.record_fallback_attempt(
                attempt_id=candidate,
                version=str(release.version),
                base_version=str(staged.get("base_version") or __version__),
                tag=str(release.tag),
                envelope_digest=envelope_digest,
                install_root=install_root,
                transaction_root=transaction_root,
            )
            if record is not None:
                attempt_id = candidate
                command.extend(["--attempt-id", attempt_id])
        if "progress" in capabilities:
            command.append("--progress")

        try:
            # The runner is a separate process with its own pinned keys. It waits
            # for this PID, re-verifies the staged tree, swaps, and only then
            # starts the updated app exactly once. Passing --relaunch is what
            # makes "Restart and install" actually restart: without it this
            # process closes and no app opens again.
            #
            # It runs hidden from the launcher's own directory, never from the
            # install root this process must release before the swap.
            subprocess.Popen(
                command,
                close_fds=True,
                cwd=str(launcher_dir),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001 - never strand the app mid-restart
            if attempt_id:
                # The runner never started, so nothing may consume this consent
                # on a later launch.
                compact_offer.discard_fallback_attempt(
                    attempt_id,
                    str(
                        handoff.get("transaction_root")
                        or compact_offer.update._default_state_root()
                    ),
                )
            reason = str(exc).strip() or "The update runner could not be started."
            self._compact_failed(reason, self._update_generation)
            self.status.setText(f"Update: {reason}")
            return

        self.update_label.setText(f"Installing Clipper {release.version}…")
        self.update_action.setEnabled(False)
        self._update_shutdown = True
        QTimer.singleShot(1200, self.close)

    def _update_status(self) -> None:
        if not self.ffmpeg_ok:
            self.analyze_btn.setToolTip(
                "FFmpeg is missing. Install it or use the portable build."
            )
        self._gpu_changed(self.gpu.isChecked())
        self._update_ai_state()

    def _update_ai_state(self) -> None:
        running = bool(getattr(self, "_job_running", False))
        installing = self.llama_install_worker is not None
        editable = not running and not installing
        model = self._current_ai_model()
        spec = next((item for item in MODELS if item.id == model), None)
        vision_ready = self._vision_ready()
        ears_selected = bool(self._current_ears_model())
        ears_ready = self._ears_ready()
        full_ready = vision_ready and (not ears_selected or ears_ready)
        if spec is not None:
            spec_ready = runtime_ready() and model_ready(spec)
            self.download_model_btn.setVisible(not spec_ready)
            self.download_model_btn.setEnabled(editable)
            size_gb = sum(item.size for item in spec.files) / 1e9
            self.download_model_btn.setText("Download")
            self.download_model_btn.setToolTip(
                f"Download {spec.name}: {size_gb:.1f} GB."
            )
            self.download_model_btn.setAccessibleName(
                f"Download {spec.name}, {size_gb:.1f} GB"
            )
            self.download_model_btn.setAccessibleDescription(
                f"Downloads the {size_gb:.1f} GB {spec.name} model to this PC."
            )
        else:
            self.download_model_btn.hide()
        self.ai_model.setEnabled(editable)
        self.ai_ears_combo.setEnabled(editable)
        self.install_ears_btn.setEnabled(editable)
        if installing:
            self.ai_state.setText("setting up")
            self.ai_state.setStyleSheet(f"color: {COLORS.caution};")
            self.ai_state.setToolTip("Finish or cancel the model download before scanning.")
        elif full_ready:
            self.ai_state.setText("ready")
            self.ai_state.setStyleSheet(f"color: {COLORS.success};")
            self.ai_state.setToolTip(
                "Vision and audio review are enabled."
                if ears_selected else "Vision is enabled. Optional audio review is off."
            )
        elif vision_ready or (ears_selected and ears_ready):
            self.ai_state.setText("partially ready")
            self.ai_state.setStyleSheet(f"color: {COLORS.caution};")
            missing = (
                "Audio ears are not ready."
                if vision_ready
                else "The vision model is not ready."
            )
            self.ai_state.setToolTip(
                f"Local AI is incomplete. {missing} Open the model picker or "
                "Install button to finish setup."
            )
        else:
            self.ai_state.setText("not ready")
            self.ai_state.setStyleSheet(f"color: {COLORS.danger};")
            self.ai_state.setToolTip(
                "Set up a vision model to enable highlighting. Audio review is optional."
            )
        if hasattr(self, "analyze_btn"):
            enabled = editable and full_ready
            self.analyze_btn.setEnabled(enabled)
            if enabled:
                self.analyze_btn.setToolTip(
                    "Run the AI director on the selected footage."
                )
                self.analyze_btn.setAccessibleDescription(
                    "Run the AI director on the selected footage."
                )
            elif running:
                self.analyze_btn.setToolTip("A scan or export is already running.")
                self.analyze_btn.setAccessibleDescription(
                    "A scan or export is already running."
                )
            else:
                if installing:
                    reason = "Finish or cancel the model download before scanning."
                elif vision_ready:
                    reason = "Set up audio review or select Off before scanning."
                else:
                    reason = "Download a vision model or connect a server before scanning."
                self.analyze_btn.setToolTip(reason)
                self.analyze_btn.setAccessibleDescription(reason)
                if not getattr(self, "_diagnostic", False):
                    # Point at the control that finishes setup, once it exists.
                    QTimer.singleShot(0, self._reveal_ai_setup)
        self._update_ai_setup()

    def _reveal_ai_setup(self) -> None:
        """Scroll the inspector to the setup affordance while it is not ready."""

        setup = getattr(self, "ai_setup", None)
        scroll = getattr(self, "left_scroll", None)
        if setup is None or scroll is None or not setup.isVisibleTo(self):
            return
        scroll.ensureWidgetVisible(setup, 0, SPACE.sm)

    def _update_ai_setup(self) -> None:
        if not hasattr(self, "ai_setup"):
            return
        worker = self.llama_install_worker
        self.ai_setup.setVisible(worker is not None or not self._vision_ready())
        self.pull_ai_btn.hide()
        self.refresh_ai_btn.hide()
        self.ai_setup_text.setVisible(worker is None)
        if worker is not None:
            self.ai_setup_title.setText(f"Setting up {worker.spec.name}")
            return
        self.ai_setup_title.setText("Local AI setup required")
        self.ai_setup_text.setText(
            "Choose a vision model and click Download, or connect a server "
            "from the AI model menu."
        )
        if not (self.pull_worker and self.pull_worker.isRunning()):
            self.ai_setup_status.hide()
            self.ai_setup_status.setText("")
            self.ai_setup_progress.hide()

    def _set_ai_setup_busy(self, busy: bool) -> None:
        for button in (self.refresh_ai_btn, self.pull_ai_btn):
            button.setEnabled(not busy)
        self.cancel_ai_btn.setVisible(busy)
        self.cancel_ai_btn.setEnabled(True)
        self.ai_setup_progress.setVisible(busy)
        self.ai_setup_progress.setRange(0, 0 if busy else 1000)
        if not busy:
            self.ai_setup_progress.setValue(0)

    def _cancel_model_pull(self) -> None:
        worker = self.llama_install_worker or self.pull_worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            self.cancel_ai_btn.setEnabled(False)
            self.ai_setup_status.setText("Cancelling model download...")

    def _begin_ollama_start(self) -> None:
        if self.ollama_poll_timer.isActive():
            return
        self.ollama_poll_deadline = time.monotonic() + 30.0
        self.ai_setup_status.setText("Starting Ollama...")
        self.ai_setup_status.show()
        self.ai_setup_status.repaint()
        if not launch_ollama_server():
            self._pending_model = None
            self.ollama_ok = False
            self._update_ai_state()
            self.ai_setup_status.setText(
                "Ollama did not start. Start it yourself, then click Refresh."
            )
            self.ai_setup_status.show()
            return
        self.ollama_poll_timer.start()

    def _poll_ollama_start(self) -> None:
        state = ollama_status(timeout=1.0)
        if state.get("ok"):
            self.ollama_poll_timer.stop()
            self.ollama_ok = True
            self.ollama_present = True
            pending = self._pending_model
            self._pending_model = None
            if pending:
                self._start_model_pull(pending)
            else:
                self._refresh_ai_models()
            return
        if time.monotonic() >= self.ollama_poll_deadline:
            self.ollama_poll_timer.stop()
            self._pending_model = None
            self.ollama_ok = False
            self._update_ai_state()
            self.ai_setup_status.setText(
                "Ollama is not responding. Start it yourself, then click Refresh."
            )
            self.ai_setup_status.show()

    def _refresh_ai_models(self) -> None:
        self.bundled_models = [
            spec
            for spec in MODELS
            if spec.engine == "llamacpp" and spec.vision
        ]
        self.bundled_ready = [
            spec
            for spec in self.bundled_models
            if runtime_ready() and model_ready(spec)
        ]
        self.vlm_available = bool(self.bundled_ready)
        preferred_bundled = self._preferred_bundled_model()
        preferred = (
            preferred_bundled.id
            if preferred_bundled is not None
            else (self.bundled_models[0].id if self.bundled_models else "")
        )
        self.ai_default = preferred
        self._populate_ai_model_combo(preferred)
        self._populate_ears_combo()
        self._update_ai_state()

    def _pull_ai_model(self) -> None:
        if self.pull_worker is not None and self.pull_worker.isRunning():
            return
        if not self.ollama_present:
            self._update_ai_setup()
            show_message(
                self,
                "Ollama is not installed",
                "Use Download to get a local model, or install Ollama "
                "yourself from ollama.com.",
                kind="warning",
            )
            return
        choices = [
            ("gemma3:4b", "3.3 GB - tested on 6 GB cards"),
            ("qwen2.5vl:7b", "6 GB - best story judgment on 8 GB+"),
            ("qwen3-vl:4b", "4 GB - alternate supported vision model"),
        ]
        labels = [f"{name}  |  {detail}" for name, detail in choices]
        default = 0 if self.low_vram else 1
        choice, accepted = QInputDialog.getItem(
            self,
            "Install vision model",
            "Choose a supported local vision model:",
            labels,
            default,
            False,
        )
        if not accepted:
            return
        model = choices[labels.index(choice)][0]
        if not self.ollama_ok:
            self._pending_model = model
            self.ai_setup_status.setText(
                f"Starting Ollama, then downloading {model}..."
            )
            self.ai_setup_status.show()
            self._begin_ollama_start()
            return
        self._start_model_pull(model)

    def _start_model_pull(self, model: str) -> None:
        self.pull_ai_btn.setEnabled(False)
        self.pull_ai_btn.setText("Starting...")
        self.ai_setup_status.setText(f"Starting download for {model}...")
        self.ai_setup_status.show()
        worker = OllamaPullWorker(model)
        worker.line.connect(self._pull_ai_line)
        worker.done.connect(self._pull_ai_done)
        self.pull_worker = worker
        worker.start()

    def _pull_ai_line(self, line: str) -> None:
        self.ai_setup_status.setText(line[:180])

    def _pull_ai_done(self, ok: bool, message: str) -> None:
        self.pull_ai_btn.setEnabled(True)
        self.pull_ai_btn.setText("Install model")
        self.ai_setup_status.setText(message)
        if not ok:
            show_message(self, "Model download failed", message, kind="warning")
            return
        self._refresh_ai_models()
        show_message(
            self,
            "Local AI ready",
            f"{message} Clipper can now analyze footage.",
            kind="info",
        )

    def _gpu_changed(self, checked: bool) -> None:
        if not self.nvenc:
            self.gpu_state.setText("N/A")
            self.gpu.setToolTip("NVENC is unavailable on this system.")
            return
        self.gpu_state.setText("On" if checked else "Off")
        self.gpu.setToolTip(
            "NVENC handles proxy encode and optional re-encode.\n"
            "Motion scoring uses OpenCV on the CPU; GPU scoring is not implemented."
        )

    def _sensitivity_changed(self, value: int) -> None:
        self.sensitivity_value.setText(f"{value}%")
        if hasattr(self, "preset_buttons"):
            self.preset_group.setExclusive(False)
            for button, preset in self.preset_buttons:
                button.setChecked(value == preset)
            self.preset_group.setExclusive(True)

    def _toggle_advanced(self, checked: bool) -> None:
        scroll = self.left_scroll.verticalScrollBar().value()
        self.advanced.setVisible(checked)
        self.advanced_toggle.setIcon(
            QIcon(CHEVRON_UP_ICON if checked else CHEVRON_DOWN_ICON)
        )
        QTimer.singleShot(
            0, lambda: self.left_scroll.verticalScrollBar().setValue(scroll)
        )

    def _low_power_changed(self, checked: bool) -> None:
        self.threads.setEnabled(not checked)
        self.sample_fps.setEnabled(not checked)
        self.proxy_width.setEnabled(not checked)
        if checked:
            self.threads.setCurrentIndex(1)
            self.sample_fps.setCurrentIndex(0)
            self.proxy_width.setCurrentIndex(0)

    def _choose_start(self) -> str:
        current = self.input_edit.text().strip()
        if current:
            target = Path(current)
            if target.is_dir():
                return str(target)
            if target.parent.is_dir():
                return str(target.parent)
        return str(Path.home())

    # --------------------------------------------------------------- input
    def _drop_input(self, path: str) -> None:
        """A dropped file or folder behaves exactly like a picked location."""

        target = str(path).strip().strip('"')
        if not target:
            return
        self.set_input(target, scan=True)

    def choose_input(self) -> None:
        self.choose_folder()

    def choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Choose gameplay folder", self._choose_start()
        )
        if path:
            self.set_input(path, scan=True)

    def choose_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose gameplay video",
            self._choose_start(),
            "Video files (*.mp4 *.mkv *.mov *.avi);;All files (*.*)",
        )
        if path:
            self.set_input(path, scan=True)

    def set_input(self, path: str, scan: bool = True) -> None:
        cleaned = str(path).strip().strip('"')
        if not cleaned:
            return
        target = Path(cleaned).expanduser()
        self.input_edit.setText(str(target))
        self.input_edit.setCursorPosition(0)
        # Auto mode resolves each file's game in the pipeline. Do not rewrite
        # the preset here: one NVIDIA parent folder can contain many games.
        if not self.output_edit.text().strip() or self.output_edit.text().strip() == "trimmed":
            base = target.parent if target.is_file() else target
            self.output_edit.setText(str(base / "trimmed"))
        self.summary = None
        self.library_scan_id = ""
        self.tree.clear()
        self._update_highlights_empty()
        self.preview_player.clear()
        self._show_evidence(None)
        self.export_btn.setEnabled(False)
        self.open_folder.setEnabled(False)
        self.file_list.clear()
        self.file_list.setVisible(False)
        if scan:
            self.scan()

    def scan(self) -> None:
        target = self.input_edit.text().strip()
        if not target:
            show_message(self, "Choose footage", "Pick a folder or drag one onto the drop zone.")
            return
        try:
            files = scan_inputs(
                target,
                recursive=self.recursive.isChecked(),
                exclude=self._output_exclude(),
            )
        except (ClipperError, OSError) as exc:
            show_message(self, "Scan failed", str(exc), kind="warning")
            return
        self.files = files
        self.file_list.clear()
        for file in files[:200]:
            item = QListWidgetItem(file.name)
            item.setToolTip(str(file))
            self.file_list.addItem(item)
        if files:
            self.file_list.setFixedHeight(min(76, max(38, 24 + 22 * min(len(files), 3))))
        self.file_list.setVisible(bool(files))
        found = len(self.files)
        self.summary_label.setText(f"{found} video(s) ready" if found else "No videos found")
        if not files:
            self.status.setText("No supported videos found in that folder.")
        else:
            self.status.setText(f"Ready to analyze {len(files)} video(s).")

    def choose_output(self) -> None:
        start = self.output_edit.text().strip() or self._choose_start()
        path = QFileDialog.getExistingDirectory(self, "Choose output folder", start)
        if path:
            self.output_edit.setText(path)

    # ------------------------------------------------------------- analysis
    def _output_exclude(self) -> Path | None:
        raw = self.output_edit.text().strip()
        return Path(raw).expanduser() if raw else None

    def _build_settings(self) -> DetectionSettings:
        settings = DetectionSettings(
            sensitivity=self.sensitivity.value() / 100.0,
            ai_min_confidence=ai_confidence_for_sensitivity(
                self.sensitivity.value() / 100.0
            ),
            pre=float(self.pre.value()),
            post=float(self.post.value()),
            max_clips=self.max_clips.value(),
            sample_fps=float(self.sample_fps.currentData()),
            proxy_width=int(self.proxy_width.currentData()),
            threads=int(self.threads.currentData() or 0),
            gpu=self.gpu.isChecked(),
            preview=True,
            ai=True,
            ai_model=self._current_ai_model(),
            ai_server_url=self.ai_server_url,
            ai_runtime="auto",
            ai_ears=bool(self._current_ears_model()),
            ai_ears_model=self._current_ears_model() or "lfm3-omni",
            ai_game="auto",
            ai_mode="director",
            game_guard=self._pause_for_game if self.game_guard.isChecked() else None,
        )
        if self.low_power.isChecked():
            settings.apply_low_power()
        return settings

    def analyze(self) -> None:
        if self.llama_install_worker is not None:
            self._reveal_ai_setup()
            return
        if not self.ffmpeg_ok:
            show_message(
                self,
                "FFmpeg missing",
                "Install FFmpeg or use the portable Windows build.",
                kind="critical",
            )
            return
        if not self._vision_ready():
            show_message(
                self,
                "Local AI not ready",
                "Download a vision model or connect a server before "
                "analyzing footage.",
                kind="warning",
            )
            self._update_ai_setup()
            return
        if self.game_guard.isChecked():
            game = self._pause_for_game()
            if game:
                show_message(
                    self,
                    "Gaming detected",
                    f"{game} is running. Clipper paused AI to keep the VRAM free.",
                    kind="warning",
                    detail=(
                        "Close the game and try again, or untick "
                        "'Pause AI while gaming' if you want to analyze anyway."
                    ),
                )
                return
        if not self.files:
            self.scan()
        if not self.files:
            show_message(
                self,
                "No footage",
                "Choose a folder with supported video files first.",
            )
            return
        self.summary = None
        self.library_scan_id = ""
        self.tree.clear()
        self._update_highlights_empty()
        self.preview_player.clear()
        self._show_evidence(None)
        self.export_btn.setEnabled(False)
        self.open_folder.setEnabled(False)
        self.progress.setValue(0)
        # A new job is a new burst. These counters feed only the highlight
        # summary label; analysis state is untouched. No total is guessed here:
        # the worker enumerates its own source, so the label counts what has
        # actually been processed until the finished summary supplies totals.
        self._live_done = 0
        self._live_clips = 0
        self.summary_label.setText("Scanning…")
        self.status.setText("Starting analysis…")
        self._set_running(True)

        settings = self._build_settings()
        self.worker = AnalyzeWorker(
            self.input_edit.text().strip(),
            settings,
            self.recursive.isChecked(),
            self.preview_dir,
            exclude=self._output_exclude(),
        )
        self.worker.progress.connect(self._on_progress)
        self.worker.file_done.connect(self._on_file_analyzed)
        self.worker.done.connect(self._on_analyzed)
        self.worker.failed.connect(self._on_failed)
        self._job_epoch += 1
        self.worker.start()

    def _progress_value_changed(self, value: int) -> None:
        """Mirror the meter value into its stable label and accessible text."""

        label = getattr(self, "progress_value", None)
        if label is not None:
            label.setText(f"{max(0, min(100, int(value)))}%")
        self.progress.setAccessibleDescription(f"{max(0, min(100, int(value)))} percent")

    def _on_progress(self, fraction: float, message: str) -> None:
        self.progress.setValue(int(max(0.0, min(1.0, fraction)) * 100))
        self.status.setText(message)

    def _on_file_analyzed(self, analysis) -> None:
        self._live_done += 1
        self._live_clips += len(analysis.clips)
        self._append_analysis(analysis)
        # No denominator: self.files is a hint from scan(), while the worker
        # re-enumerates the source itself. Count what has actually finished.
        self.summary_label.setText(
            f"{self._count_text(self._live_clips, 'clip')} · "
            f"{self._count_text(self._live_done, 'file')} processed"
        )
        if analysis.error:
            self.status.setText(f"Scanned {analysis.name}: failed")
        else:
            self.status.setText(f"Scanned {analysis.name}: {len(analysis.clips)} clip(s)")

    @staticmethod
    def _count_text(count: int, word: str) -> str:
        return f"{count} {word}" if count == 1 else f"{count} {word}s"

    def _summary_text(self, clips: int, files: int) -> str:
        clip_word = "clip" if clips == 1 else "clips"
        file_word = "file" if files == 1 else "files"
        return f"{clips} {clip_word} · {files} {file_word}"

    def _on_analyzed(self, summary: AnalysisSummary) -> None:
        self.summary = summary
        library_error = self._save_summary_to_library(summary)
        self._set_running(False)
        self.progress.setValue(100)
        if self.tree.topLevelItemCount() == 0:
            self._populate(summary)
        else:
            self._sync_tree_clip_ids()
            current = self.tree.currentItem()
            if current is not None:
                self._show_preview(current)
            self.summary_label.setText(
                self._summary_text(summary.total_clips, len(summary.files))
            )
            self._update_selection_label()
        failed = [item for item in summary.files if item.error]
        status = f"Found {summary.total_clips} clip(s) in {len(summary.files)} file(s)."
        if failed:
            first = failed[0]
            reason = str(first.error or "").split(".")[0].strip()
            status = (
                f"Stopped: {len(failed)} file(s) could not be scanned. "
                f"{first.name}: {reason}."
            )
        if library_error:
            status += f" Library save failed: {library_error}"
        elif self.library_scan_id and not failed:
            status += " Saved to Library."
        elif self.library_scan_id:
            status += " Partial result saved to Library; failed files are not marked as seen."
        self.status.setText(status)
        self.open_folder.setEnabled(summary.total_clips > 0)
        if self._screenshot_path:
            QTimer.singleShot(1200, self._capture_screenshot)

    def _save_summary_to_library(self, summary: AnalysisSummary) -> str:
        try:
            self.library.save(summary)
            self.library_scan_id = summary.scan_id
            return ""
        except (LibraryError, OSError, TypeError, ValueError) as exc:
            self.library_scan_id = ""
            return str(exc)

    def _sync_tree_clip_ids(self) -> None:
        if self.summary is None:
            return
        by_path: dict[str, list[ClipWindow]] = {
            analysis.path: analysis.clips for analysis in self.summary.files
        }
        self.tree.blockSignals(True)
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            video = item.data(0, ROLE_VIDEO)
            clip_index = item.data(0, ROLE_INDEX)
            if video is None or clip_index is None:
                continue
            clips = by_path.get(str(video), [])
            if not (0 <= int(clip_index) < len(clips)):
                continue
            clip = clips[int(clip_index)]
            item.setData(0, ROLE_CLIP_ID, clip.id)
            item.setData(0, ROLE_CLIP, clip)
            item.setCheckState(0, Qt.Checked if clip.keep else Qt.Unchecked)
            item.setToolTip(6, self._row_meta(clip))
            for column in self._MONO_COLUMNS:
                item.setFont(column, self._mono_font)
        self.tree.blockSignals(False)
        self._update_selection_label()

    def _on_failed(self, message: str) -> None:
        self._set_running(False)
        self.progress.setValue(0)
        if message == "Cancelled":
            self.status.setText(self._cancelled_scan_text())
        else:
            self.status.setText("Analysis failed.")
            if self._screenshot_path:
                QTimer.singleShot(300, self._capture_screenshot)
            else:
                show_message(self, "Analysis failed", message, kind="critical")

    def _cancelled_scan_text(self) -> str:
        """A cancelled scan says how far it got and what the rows mean.

        Rows already appended stay in the list and export stays disabled, so the
        text has to describe a partial result rather than a bare stop.
        """

        files = self._count_text(self._live_done, "file")
        clips = self._count_text(self._live_clips, "clip")
        if not self._live_done:
            return (
                "Cancelled before any file finished. "
                "No partial results were kept."
            )
        return (
            f"Cancelled after {files} and {clips}. "
            "Partial results are kept in the list; export stays off until "
            "a scan finishes."
        )

    def _capture_screenshot(self) -> None:
        if self._screenshot_path:
            self._screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            self.grab().save(str(self._screenshot_path))
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _populate(self, summary: AnalysisSummary) -> None:
        self.tree.clear()
        for analysis in summary.files:
            self._append_analysis(analysis, select_first=False)
        self.summary_label.setText(
            self._summary_text(summary.total_clips, len(summary.files))
        )
        self._update_highlights_empty()
        self._update_selection_label()
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item.data(0, ROLE_VIDEO) is not None:
                self.tree.setCurrentItem(item)
                self._show_preview(item)
                break

    def _append_analysis(self, analysis, select_first: bool = True) -> None:
        self.tree.blockSignals(True)
        first_clip: QTreeWidgetItem | None = None
        if analysis.error:
            item = QTreeWidgetItem(
                ["", analysis.name, "", "", "", "", analysis.error]
            )
            item.setToolTip(1, analysis.path)
            item.setToolTip(6, analysis.error)
            item.setData(0, ROLE_ERROR, analysis.error)
            item.setData(0, ROLE_NAME, analysis.name)
            # state.danger.strong per DESIGN.md section 4: Qt.red is 4.22:1.
            item.setForeground(6, QColor(COLORS.danger))
            for column in self._MONO_COLUMNS:
                item.setFont(column, self._mono_font)
            self.tree.addTopLevelItem(item)
        else:
            for index, clip in enumerate(analysis.clips):
                item = QTreeWidgetItem(
                    [
                        "",
                        analysis.name,
                        _clock(clip.start),
                        _clock(clip.end),
                        _clock(clip.duration),
                        str(clip.score_pct),
                        clip.reason,
                    ]
                )
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(0, Qt.Checked if clip.keep else Qt.Unchecked)
                item.setTextAlignment(0, Qt.AlignCenter)
                item.setTextAlignment(2, Qt.AlignCenter)
                item.setTextAlignment(3, Qt.AlignCenter)
                item.setTextAlignment(4, Qt.AlignCenter)
                item.setTextAlignment(5, Qt.AlignCenter)
                item.setData(0, ROLE_VIDEO, analysis.path)
                item.setData(0, ROLE_START, float(clip.start))
                item.setData(0, ROLE_END, float(clip.end))
                item.setData(0, ROLE_INDEX, index)
                item.setData(0, ROLE_NAME, analysis.name)
                item.setData(0, ROLE_CLIP_ID, clip.id)
                # The live scan appends rows before the Library save assigns
                # clip ids, so the row must also carry the clip itself; the
                # evidence tab reads it directly while detection is running.
                item.setData(0, ROLE_CLIP, clip)
                for column in self._MONO_COLUMNS:
                    item.setFont(column, self._mono_font)
                preview = _preview_for_clip(analysis, index)
                if preview:
                    item.setData(0, ROLE_PREVIEW, preview)
                item.setToolTip(
                    0,
                    "Uncheck to reject this clip in the Library and skip "
                    "Export selected.",
                )
                item.setToolTip(1, analysis.path)
                item.setToolTip(6, self._row_meta(clip))
                self.tree.addTopLevelItem(item)
                if first_clip is None:
                    first_clip = item
            if not analysis.clips:
                warning = next(
                    (
                        str(text).strip()
                        for text in analysis.warnings
                        if str(text).strip()
                    ),
                    "",
                )
                if warning:
                    item = QTreeWidgetItem(
                        ["", analysis.name, "", "", "", "", warning]
                    )
                    item.setToolTip(1, analysis.path)
                    item.setToolTip(
                        6,
                        "\n".join(str(text) for text in analysis.warnings),
                    )
                    # Contract literal: test_desktop_contract names this exact
                    # ink, and it equals COLORS.warning. Documented exception.
                    item.setForeground(6, QColor("#d8a23f"))
                    self.tree.addTopLevelItem(item)
        self.tree.blockSignals(False)
        self.select_all_btn.show()
        self.select_none_btn.show()
        self._update_highlights_empty()
        self._update_selection_label()
        if select_first and self.tree.currentItem() is None and first_clip is not None:
            self.tree.setCurrentItem(first_clip)
            self._show_preview(first_clip)

    @staticmethod
    def _row_meta(clip: ClipWindow) -> str:
        """Durable Why tooltip: reason plus the saved note and tags."""

        meta = clip.reason
        if clip.note:
            meta = f"{meta}\nNote: {clip.note}"
        if clip.tags:
            meta = f"{meta}\nTags: {', '.join(clip.tags)}"
        return meta

    def _clip_check_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if column != 0 or item.data(0, ROLE_VIDEO) is None:
            return
        clip_id = item.data(0, ROLE_CLIP_ID)
        if clip_id and self.library_scan_id:
            keep = item.checkState(0) == Qt.Checked
            clip = self._clip_for_id(str(clip_id))
            if clip is not None:
                clip.keep = keep
            try:
                self.library.set_clip(self.library_scan_id, str(clip_id), keep=keep)
            except LibraryError as exc:
                self.status.setText(f"Could not save the clip decision: {exc}")
        self._update_selection_label()

    def _set_all_checked(self, checked: bool) -> None:
        self.tree.blockSignals(True)
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item.data(0, ROLE_VIDEO) is None:
                continue
            item.setCheckState(0, Qt.Checked if checked else Qt.Unchecked)
            clip_id = item.data(0, ROLE_CLIP_ID)
            if clip_id:
                clip = self._clip_for_id(str(clip_id))
                if clip is not None:
                    clip.keep = checked
        self.tree.blockSignals(False)
        if self.library_scan_id:
            try:
                self.library.set_all_keep(self.library_scan_id, checked)
            except LibraryError as exc:
                self.status.setText(f"Could not save clip decisions: {exc}")
        self._update_selection_label()

    def _clip_for_item(self, item: QTreeWidgetItem | None) -> ClipWindow | None:
        """Resolve the clip behind a row, id or not.

        Live scan rows exist before the Library save mints clip ids, so the id
        lookup alone answers ``None`` for every selection during detection.
        The row carries its clip directly for that window; older rows fall back
        to the id.
        """

        if item is None:
            return None
        clip = item.data(0, ROLE_CLIP)
        if isinstance(clip, ClipWindow):
            return clip
        return self._clip_for_id(str(item.data(0, ROLE_CLIP_ID) or ""))

    def _clip_for_id(self, clip_id: str) -> ClipWindow | None:
        if not clip_id or self.summary is None:
            return None
        for analysis in self.summary.files:
            for clip in analysis.clips:
                if clip.id == clip_id:
                    return clip
        return None

    def _update_selection_label(self) -> None:
        total = 0
        selected = 0
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item.data(0, ROLE_VIDEO) is None:
                continue
            total += 1
            if item.checkState(0) == Qt.Checked:
                selected += 1
        if total:
            self.selection_label.setText(f"{selected} of {total} selected")
        else:
            self.selection_label.setText("")
        running = self._job_running
        has_summary = bool(self.summary and self.summary.total_clips)
        self.export_btn.setEnabled(selected > 0 and has_summary and not running)
        self.export_all_btn.setEnabled(has_summary and not running)

    def _selected_summary(self) -> AnalysisSummary | None:
        if self.summary is None:
            return None
        selected: dict[str, list[int]] = {}
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item.checkState(0) != Qt.Checked:
                continue
            video = item.data(0, ROLE_VIDEO)
            clip_index = item.data(0, ROLE_INDEX)
            if video is None or clip_index is None:
                continue
            selected.setdefault(str(video), []).append(int(clip_index))
        files = []
        for analysis in self.summary.files:
            indices = sorted(set(selected.get(analysis.path, [])))
            if not indices:
                continue
            clips = [analysis.clips[i] for i in indices if i < len(analysis.clips)]
            previews = [
                _preview_for_clip(analysis, i)
                for i in indices
                if i < len(analysis.clips)
            ]
            files.append(replace(analysis, clips=clips, previews=previews))
        if not files:
            return None
        return replace(self.summary, files=files)

    # Start, End, Length, and Score; QSS cannot address one tree column.
    _MONO_COLUMNS = (2, 3, 4, 5)

    def _tree_double_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        if item is not None and item.data(0, ROLE_VIDEO) is not None:
            self.preview_player.toggle_play()

    def _show_preview(self, current: QTreeWidgetItem | None, previous=None) -> None:
        if current is None:
            self.preview_player.clear()
            self._show_evidence(None)
            return
        failure = str(current.data(0, ROLE_ERROR) or "")
        if failure:
            self.preview_player.clear()
            self._show_failure(failure)
            return
        if current.data(0, ROLE_VIDEO) is None:
            self.preview_player.clear()
            self._show_evidence(None)
            return
        video = current.data(0, ROLE_VIDEO)
        start = current.data(0, ROLE_START)
        end = current.data(0, ROLE_END)
        poster = current.data(0, ROLE_PREVIEW)
        if not video or start is None or end is None:
            self.preview_player.clear()
            self._show_evidence(None)
            return
        self.preview_player.load(
            str(video),
            float(start),
            float(end),
            str(poster) if poster else None,
        )
        clip = self._clip_for_item(current)
        self._show_evidence(clip)

    def _show_failure(self, message: str) -> None:
        """Show the full failure reason for a file that produced no clips."""

        self._meta_clip_id = ""
        self._meta_dirty = False
        self._loading_meta = True
        self.note_edit.clear()
        self.tags_edit.clear()
        self._loading_meta = False
        self._set_meta_editable(False)
        self.evidence.setHtml(
            f"<div style='color:{COLORS.danger}; font-weight:600; "
            f"margin-bottom:{SPACE.sm}px;'>Scan failed for this file</div>"
            f"<div style='color:{COLORS.secondary}; white-space:pre-wrap;'>"
            f"{html.escape(message)}</div>"
        )

    def _set_meta_editable(self, editable: bool) -> None:
        """Enable Note/Tags only when the clip can actually store them.

        A live scan row has no clip id until the finished scan is saved to the
        Library, so text entered then would be dropped on completion.
        """

        self.note_edit.setEnabled(editable)
        self.tags_edit.setEnabled(editable)
        note_tip = (
            "Saved locally with this clip in the Library."
            if editable
            else "Available once detection finishes and the clip is saved."
        )
        tags_tip = (
            "Saved locally. Use tags like funny, clutch, or to-post."
            if editable
            else "Available once detection finishes and the clip is saved."
        )
        self.note_edit.setToolTip(note_tip)
        self.tags_edit.setToolTip(tags_tip)

    def _show_evidence(self, clip: ClipWindow | None) -> None:
        if self._meta_dirty and self._meta_clip_id and not self._loading_meta:
            self._save_clip_meta()
        if clip is None:
            self._meta_clip_id = ""
            self._meta_dirty = False
            self.evidence.setHtml(
                f"<div style='color:{COLORS.placeholder};'>Select a clip to see the "
                "transcript, HUD proof, audio signals, and model reasoning.</div>"
            )
            self._loading_meta = True
            self.note_edit.clear()
            self.tags_edit.clear()
            self._loading_meta = False
            self._set_meta_editable(False)
            return
        self._loading_meta = True
        self._meta_clip_id = clip.id
        self._meta_dirty = False
        self.note_edit.setText(clip.note)
        self.tags_edit.setText(", ".join(clip.tags))
        self._loading_meta = False
        self._set_meta_editable(bool(clip.id))
        self.evidence.setHtml(self._evidence_html(clip))

    def _mark_meta_dirty(self) -> None:
        if not self._loading_meta:
            self._meta_dirty = True

    def _item_for_clip_id(self, clip_id: str) -> QTreeWidgetItem | None:
        if not clip_id:
            return None
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if str(item.data(0, ROLE_CLIP_ID) or "") == clip_id:
                return item
        return None

    def _evidence_html(self, clip: ClipWindow) -> str:
        evidence = clip.evidence or {}
        esc = html.escape

        stamp_ink = COLORS.muted
        accent_ink = COLORS.caution

        def section(title: str, body: str) -> str:
            if not body:
                return ""
            return (
                f"<div style='margin-top:{SPACE.md}px;'>"
                f"<div style='color:{COLORS.text};font-weight:600;"
                f"font-size:{TYPE.label}px;'>{esc(title)}</div>"
                f"<div style='margin-top:3px;color:{COLORS.secondary};"
                f"font-size:{TYPE.caption}px;'>{body}</div>"
                f"</div>"
            )

        kind = str(evidence.get("kind") or "moment")
        model = str(evidence.get("model") or "local model")
        confidence = int(round(float(evidence.get("confidence", clip.score) or 0.0) * 100))
        header = (
            f"<div style='font-size:{TYPE.body}px;font-weight:600;"
            f"color:{COLORS.text};'>"
            f"{esc(clip.reason or 'Selected moment')}</div>"
            f"<div style='margin-top:{SPACE.xs}px;color:{COLORS.placeholder};"
            f"font-size:{TYPE.caption}px;'>"
            f"{esc(kind)} · {confidence}% · {esc(model)}</div>"
        )
        proof = section(
            "Director evidence",
            esc(str(evidence.get("director") or evidence.get("summary") or clip.reason)),
        )
        transcript = ""
        lines = evidence.get("transcript")
        if isinstance(lines, list) and lines:
            rows = []
            for line in lines[:16]:
                if not isinstance(line, dict):
                    continue
                stamp = _clock(float(line.get("start", 0.0) or 0.0))
                tags = str(line.get("tags") or "").strip()
                suffix = (
                    f" <span style='color:{accent_ink};'>[{esc(tags)}]</span>"
                    if tags
                    else ""
                )
                rows.append(
                    f"<div style='margin:2px 0;'>"
                    f"<span style='color:{stamp_ink};font-family:{TYPE.mono_family};'>"
                    f"{stamp}</span> "
                    f"{esc(str(line.get('text') or ''))}{suffix}</div>"
                )
            transcript = section("Transcript", "".join(rows))
        hud = ""
        hud_lines = evidence.get("hud")
        if isinstance(hud_lines, list) and hud_lines:
            rows = []
            for line in hud_lines[:10]:
                if not isinstance(line, dict):
                    continue
                stamp = _clock(float(line.get("time", 0.0) or 0.0))
                rows.append(
                    f"<div style='margin:2px 0;'>"
                    f"<span style='color:{stamp_ink};font-family:{TYPE.mono_family};'>"
                    f"{stamp}</span> "
                    f"{esc(str(line.get('text') or ''))}</div>"
                )
            hud = section("HUD proof", "".join(rows))
        ears = evidence.get("ears")
        ears_html = ""
        if isinstance(ears, dict) and ears:
            bits = []
            if ears.get("tone"):
                bits.append(f"tone: {ears.get('tone')}")
            if ears.get("laughter"):
                bits.append("laughter")
            if ears.get("score") is not None:
                bits.append(f"score: {ears.get('score')}")
            if ears.get("reason"):
                bits.append(str(ears.get("reason")))
            ears_html = section("Audio ears", esc(" · ".join(bits)))
        signal = evidence.get("signal")
        signal_html = ""
        if isinstance(signal, dict) and signal:
            labels = signal.get("labels")
            label_text = ", ".join(str(item) for item in labels) if isinstance(labels, list) else ""
            measured = []
            for key in ("laugh", "cheer", "shout", "jerk", "loud", "wps"):
                if signal.get(key) not in (None, 0, 0.0, ""):
                    measured.append(f"{key}: {signal.get(key)}")
            if label_text or measured:
                signal_html = section(
                    "Audio and motion",
                    esc(" · ".join(([label_text] if label_text else []) + measured)),
                )
        reviewed = ""
        windows = evidence.get("reviewed_windows")
        if isinstance(windows, list) and windows:
            rows = []
            for window in windows[:8]:
                if not isinstance(window, dict):
                    continue
                rows.append(
                    "<div style='margin:2px 0;'>"
                    f"<span style='color:{stamp_ink};font-family:{TYPE.mono_family};'>"
                    f"{_clock(float(window.get('start', 0.0) or 0.0))}"
                    f"-{_clock(float(window.get('end', 0.0) or 0.0))}</span> "
                    f"{esc(str(window.get('kind') or ''))} "
                    f"<span style='color:{accent_ink};'>"
                    f"{int(round(float(window.get('score', 0.0) or 0.0) * 100))}%</span> "
                    f"{esc(str(window.get('summary') or ''))}</div>"
                )
            reviewed = section("Reviewed windows", "".join(rows))
        final = evidence.get("final")
        final_html = ""
        if isinstance(final, dict) and final.get("kept"):
            final_html = section(
                "Final edit",
                esc(
                    f"kept at {_clock(float(final.get('start', 0.0) or 0.0))}"
                    f"-{_clock(float(final.get('end', 0.0) or 0.0))}"
                    f" · {str(final.get('proof') or final.get('summary') or 'confirmed')}"
                ),
            )
        exports = ""
        if clip.exports:
            rows = [
                f"<div style='margin:2px 0;'>{esc(str(item.get('preset') or 'export'))} · "
                f"{esc(Path(str(item.get('path') or '')).name)}</div>"
                for item in clip.exports[-5:]
                if isinstance(item, dict)
            ]
            exports = section("Exports", "".join(rows))
        notes = ""
        if clip.note or clip.tags:
            bits = []
            if clip.note:
                bits.append(f"Note: {esc(clip.note)}")
            if clip.tags:
                bits.append(f"Tags: {esc(', '.join(clip.tags))}")
            notes = section("Your notes", "<br>".join(bits))
        return (
            f"<div style='font-family:{TYPE.family};'>"
            + header
            + proof
            + transcript
            + hud
            + ears_html
            + signal_html
            + reviewed
            + final_html
            + exports
            + notes
            + "</div>"
        )

    def _save_clip_meta(self) -> None:
        if self._loading_meta or not self.library_scan_id:
            return
        clip_id = self._meta_clip_id
        clip = self._clip_for_id(clip_id)
        if clip is None:
            return
        note = self.note_edit.text().strip()[:500]
        tags = list(
            dict.fromkeys(
                part.strip().lower()
                for part in self.tags_edit.text().split(",")
                if part.strip()
            )
        )[:12]
        clip.note = note
        clip.tags = tags
        self._meta_dirty = False
        try:
            self.library.set_clip(
                self.library_scan_id,
                clip_id,
                note=note,
                tags=tags,
            )
        except LibraryError as exc:
            self.status.setText(f"Could not save the clip note: {exc}")
        item = self._item_for_clip_id(clip_id)
        if item is not None:
            item.setToolTip(
                6,
                clip.reason
                + (f"\nNote: {note}" if note else "")
                + (f"\nTags: {', '.join(tags)}" if tags else ""),
            )
        current = self.tree.currentItem()
        if (
            current is not None
            and str(current.data(0, ROLE_CLIP_ID) or "") == clip_id
        ):
            scroll = self.evidence.verticalScrollBar().value()
            self.evidence.setHtml(self._evidence_html(clip))
            self.evidence.verticalScrollBar().setValue(scroll)

    # ---------------------------------------------------------------- export
    def export(self, selected_only: bool = True) -> None:
        summary = self._selected_summary() if selected_only else self.summary
        if not summary or summary.total_clips == 0:
            if selected_only:
                show_message(
                    self,
                    "No clips selected",
                    "Tick at least one clip checkbox, or use Export all.",
                )
            return
        output = self.output_edit.text().strip()
        if not output:
            # The folder field lives in the disclosure body. Show it before the
            # native picker so the chosen path lands in a visible field. The
            # prompt itself is unchanged.
            if not self._export_settings_open():
                self._export_settings_user_choice = True
                self._apply_export_density()
            self.choose_output()
            output = self.output_edit.text().strip()
        if not output:
            show_message(self, "Output folder", "Choose an output folder first.")
            return
        settings = self._build_settings()
        self._export_settings_dirty = False
        self._set_running(True)
        self.progress.setValue(0)
        self.export_status.setText(
            f"Exporting {summary.total_clips} selected clip(s)…"
            if selected_only
            else f"Exporting all {summary.total_clips} clip(s)…"
        )
        self.export_worker = ExportWorker(
            summary,
            output,
            settings.threads,
            preset_id=str(self.export_preset.currentData() or "lossless"),
            filename_template=self.filename_edit.text().strip() or DEFAULT_TEMPLATE,
            reframe_mode=str(self.reframe_mode.currentData() or "auto"),
        )
        self.export_worker.progress.connect(self._on_progress)
        self.export_worker.done.connect(self._on_exported)
        self.export_worker.failed.connect(self._on_export_failed)
        self._job_epoch += 1
        self.export_worker.start()

    def _on_exported(self, result) -> None:
        self._set_running(False)
        cancelled = bool(getattr(result, "cancelled", False))
        completed = len(getattr(result, "outputs", []) or [])
        if not cancelled:
            self.progress.setValue(100)
        else:
            # A cancelled run has a real completed portion; showing a full bar
            # would claim an export that never finished.
            self.progress.setValue(
                max(
                    0,
                    min(
                        99,
                        int(
                            100
                            * completed
                            / max(1, int(getattr(result, "clips_total", 0) or 1))
                        ),
                    ),
                )
            )
        self.last_output_dir = str(Path(self.output_edit.text().strip()).resolve())
        history_error = ""
        if self.library_scan_id and getattr(result, "items", None):
            try:
                self.library.record_exports(self.library_scan_id, result.items)
            except (LibraryError, OSError, TypeError, ValueError) as exc:
                history_error = str(exc)
            for item in result.items:
                if item.error or not item.path:
                    continue
                clip = self._clip_for_id(item.clip_id)
                if clip is not None:
                    clip.exports.append(
                        {"path": item.path, "preset": item.preset, "at": item.at}
                    )
                    clip.exports = clip.exports[-20:]
        if result.errors:
            self.export_status.setText(
                f"{completed} exported, {len(result.errors)} failed."
                + (f" Library history failed: {history_error}" if history_error else "")
            )
            detail = "\n".join(result.errors[:8])
            if result.warnings:
                detail += "\n\n" + "\n".join(result.warnings[:5])
            if history_error:
                detail += f"\n\nLibrary history failed: {history_error}"
            show_message(
                self,
                "Export finished with errors",
                detail,
                kind="warning",
            )
        elif cancelled:
            extra = f" {result.warnings[0]}" if result.warnings else ""
            if history_error:
                extra += f" Library history failed: {history_error}"
            if completed:
                self.export_status.setText(
                    f"Export cancelled after {completed} clip(s). "
                    f"Finished clips are kept.{extra}"
                )
            else:
                self.export_status.setText(f"Export cancelled before any clip finished.{extra}")
        else:
            extra = f" {result.warnings[0]}" if result.warnings else ""
            if history_error:
                extra += f" Library history failed: {history_error}"
            self.export_status.setText(
                f"Exported {completed} clip(s).{extra}"
            )
        self.open_folder.setEnabled(True)
        self._show_evidence(self._clip_for_item(self.tree.currentItem()))

    def _on_export_failed(self, message: str) -> None:
        self._set_running(False)
        if message == "Cancelled":
            self.export_status.setText("Export cancelled.")
        else:
            self.export_status.setText("Export failed.")
            show_message(self, "Export failed", message, kind="critical")

    def open_output(self) -> None:
        target = self.last_output_dir or self.output_edit.text().strip()
        if target and Path(target).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(target).resolve())))

    def cancel_current(self) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
        if self.queue_worker and self.queue_worker.isRunning():
            self.queue_worker.cancel()
        if self.export_worker and self.export_worker.isRunning():
            self.export_worker.cancel()
        model = self._current_ai_model()
        if model:
            QTimer.singleShot(
                1500,
                lambda: threading.Thread(
                    target=unload_model,
                    args=(model,),
                    daemon=True,
                ).start(),
            )
        self.status.setText("Cancelling…")

    def _set_running(self, running: bool) -> None:
        self._job_running = running
        self.analyze_btn.setEnabled(not running)
        if running:
            self.export_btn.setEnabled(False)
            self.export_all_btn.setEnabled(False)
        else:
            self._update_selection_label()
        self.scan_btn.setEnabled(not running)
        self.cancel_btn.setEnabled(running)
        self.input_edit.setEnabled(not running)
        self.output_edit.setEnabled(not running)
        self.export_preset.setEnabled(not running)
        self.filename_edit.setEnabled(not running)
        self._export_preset_changed()
        self.library_btn.setEnabled(not running)
        self.queue_btn.setEnabled(not running)
        self._update_ai_state()

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _busy(self) -> bool:
        return bool(
            self.llama_install_worker is not None
            or (self.worker and self.worker.isRunning())
            or (self.queue_worker and self.queue_worker.isRunning())
            or (self.export_worker and self.export_worker.isRunning())
            or (self.update_download_worker and self.update_download_worker.isRunning())
        )

    def _pause_for_game(self) -> str | None:
        if self._diagnostic:
            return None
        if not self.game_guard.isChecked():
            return None
        from .gameguard import detect_running_game

        return detect_running_game()

    def _poll_game(self) -> None:
        if self._diagnostic or not hasattr(self, "game_guard"):
            return
        if not self.game_guard.isChecked():
            self._detected_game = None
            return
        from .gameguard import detect_running_game

        game = detect_running_game()
        if not game:
            self._detected_game = None
            return
        if game == self._detected_game:
            return
        self._detected_game = game
        if not self._busy() and self.vlm_available:
            model = self._current_ai_model()
            # Only the backend that is actually holding a Clipper model is
            # touched: any owned bundled runtime is stopped, and only the
            # selected Ollama model (never another app's) is unloaded.
            self._ai_release.set()
            epoch = self._job_epoch

            def release() -> None:
                try:
                    _release_ai_backend(
                        model,
                        lambda: self._job_epoch == epoch and not self._busy(),
                    )
                finally:
                    self._ai_release.clear()

            threading.Thread(target=release, daemon=True).start()

    def eventFilter(self, obj, event):  # noqa: N802
        # Child widgets swallow mouse presses, so the main window never sees a
        # press on the margin over a panel. Watch presses app-wide and start the
        # native resize loop ourselves when the cursor is on this window's edge.
        try:
            if event.type() == QEvent.ToolTip and isinstance(obj, QWidget):
                text = obj.toolTip()
                if text and len(text) > 90:
                    QToolTip.showText(
                        event.globalPos(),
                        _wrap_tooltip(text),
                        obj,
                    )
                    return True
            if (
                os.name == "nt"
                and event.type() == QEvent.MouseButtonPress
                and event.button() == Qt.LeftButton
                and isinstance(obj, QWidget)
                and obj.window() is self
                and not self.isMaximized()
            ):
                pos = obj.mapTo(self, event.position().toPoint())
                border = 8
                edges = Qt.Edges()
                if pos.x() < border:
                    edges |= Qt.LeftEdge
                elif pos.x() >= self.width() - border:
                    edges |= Qt.RightEdge
                if pos.y() < border:
                    edges |= Qt.TopEdge
                elif pos.y() >= self.height() - border:
                    edges |= Qt.BottomEdge
                if edges:
                    handle = self.windowHandle()
                    if handle is not None and handle.startSystemResize(edges):
                        return True
        except (RuntimeError, TypeError):
            pass
        return False

    def _clamp_to_screen(self) -> None:
        screen = QGuiApplication.screenAt(self.frameGeometry().center())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        # QScreen.availableGeometry() is already in logical pixels. Do not
        # divide by devicePixelRatio here.
        available = screen.availableGeometry()
        min_width = max(320, min(1040, available.width() - 20))
        min_height = max(240, min(720, available.height() - 20))
        self.setMinimumSize(min_width, min_height)
        frame = self.frameGeometry()
        width = max(min(frame.width(), available.width()), min_width)
        height = max(min(frame.height(), available.height()), min_height)
        x = max(available.left(), min(frame.left(), available.right() - width + 1))
        y = max(available.top(), min(frame.top(), available.bottom() - height + 1))
        if (x, y, width, height) != (frame.x(), frame.y(), frame.width(), frame.height()):
            self.setGeometry(x, y, width, height)

    def _position_size_grip(self) -> None:
        if hasattr(self, "size_grip"):
            self.size_grip.move(self.width() - self.size_grip.width() - 2, self.height() - self.size_grip.height() - 2)
            self.size_grip.raise_()

    def _balance_detail_splitter(self) -> None:
        """Give the viewer its computed share without stealing the export block.

        The splitter starts at the 62/38 share. The table floor (four full rows
        plus its header) has priority, and the detail pane holds its own floor.
        Both are computed from the real splitter height, so the compact window
        keeps four rows and a usable viewer, while the representative window
        reaches the 240 DIP preview target. A user drag wins until the window is
        resized to a size where the floors no longer fit.
        """

        splitter = getattr(self, "table_preview_splitter", None)
        tabs = getattr(self, "detail_tabs", None)
        if splitter is None or tabs is None or self._detail_balancing:
            return
        total = splitter.height() - splitter.handleWidth()
        table_floor = self.tree.minimumHeight()
        detail_floor = tabs.minimumHeight()
        if total <= table_floor + detail_floor:
            return
        current = splitter.sizes()
        if self._detail_user_moved and current and current[1] >= detail_floor:
            # A drag wins while both floors still fit.
            return
        # The viewer wants 240 DIP; the table floor of four rows and the pane
        # floor are honored first. The 62/38 share is only a fallback when the
        # pane has no room for 240.
        share = int(round(total * DETAIL_INITIAL_SHARE[1] / 100))
        wanted_viewer = SUPPORTED_PREVIEW_MIN_HEIGHT
        room = total - table_floor
        if room >= detail_floor:
            target = max(
                min(wanted_viewer, room) + self._detail_chrome(),
                detail_floor,
            )
            target = max(target, min(share, room))
        else:
            target = detail_floor
        detail = min(max(target, detail_floor), total - table_floor)
        if current and abs(current[1] - detail) <= 1:
            return
        self._detail_balancing = True
        try:
            splitter.setSizes([total - detail, detail])
        finally:
            self._detail_balancing = False

    def _detail_chrome(self) -> int:
        """The tab bar sits above the preview inside the detail pane."""

        tabs = getattr(self, "detail_tabs", None)
        if tabs is None:
            return 0
        bar = tabs.tabBar()
        if bar is None:
            return 0
        # The laid-out height includes the theme padding; the size hint does
        # not. The tab pane's own hairline sits below the bar, so it is counted
        # too: a 2 px error there is a 2 px preview shortfall.
        return max(bar.height(), bar.sizeHint().height()) + 2 * SIZE.border

    def _detail_moved(self, *_args) -> None:
        if not self._detail_balancing:
            self._detail_user_moved = True

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # The tab bar and header reach their final size only once shown.
        QTimer.singleShot(0, self._refresh_compact_layout)
        if os.name != "nt":
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = int(self.winId())
            get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_long.restype = ctypes.c_longlong
            set_long.restype = ctypes.c_longlong
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
            GWL_STYLE = -16
            WS_THICKFRAME = 0x00040000
            style = get_long(hwnd, GWL_STYLE)
            if not style & WS_THICKFRAME:
                set_long(hwnd, GWL_STYLE, style | WS_THICKFRAME)
                user32.SetWindowPos(
                    hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020
                )
        except Exception:
            pass
        self._clamp_to_screen()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_size_grip()
        self._refresh_compact_layout()

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.WindowStateChange and hasattr(self, "max_btn"):
            self.max_btn.setIcon(
                _window_icon("restore" if self.isMaximized() else "max")
            )
        super().changeEvent(event)

    def nativeEvent(self, event_type, message):  # noqa: N802
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes

                msg = wintypes.MSG.from_address(int(message))
                if msg.message == 0x0084:  # WM_NCHITTEST
                    x = ctypes.c_short(msg.lParam & 0xFFFF).value
                    y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value

                    class POINT(ctypes.Structure):
                        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

                    point = POINT(x, y)
                    ctypes.windll.user32.ScreenToClient(int(self.winId()), ctypes.byref(point))
                    dpr = self.devicePixelRatioF() or 1.0
                    cx = int(point.x / dpr)
                    cy = int(point.y / dpr)
                    width = self.width()
                    height = self.height()
                    border = 6
                    if not self.isMaximized():
                        left = cx < border
                        right = cx >= width - border
                        top = cy < border
                        bottom = cy >= height - border
                        if top and left:
                            return True, 13  # HTTOPLEFT
                        if top and right:
                            return True, 14  # HTTOPRIGHT
                        if bottom and left:
                            return True, 16  # HTBOTTOMLEFT
                        if bottom and right:
                            return True, 17  # HTBOTTOMRIGHT
                        if left:
                            return True, 10  # HTLEFT
                        if right:
                            return True, 11  # HTRIGHT
                        if top:
                            return True, 12  # HTTOP
                        if bottom:
                            return True, 15  # HTBOTTOM
                    # Header is the drag handle, but interactive header controls
                    # must receive their normal clicks at every DPI. Use the
                    # actual laid-out header geometry instead of a fixed height.
                    header = getattr(self, "_header_layout", None)
                    if header is not None and self.centralWidget() is not None:
                        origin = self.centralWidget().mapTo(self, QPoint(0, 0))
                        if header.geometry().translated(origin).contains(QPoint(cx, cy)):
                            widget = self.childAt(QPoint(cx, cy))
                            if isinstance(widget, QAbstractButton):
                                return False
                            return True, 2  # HTCAPTION
            except Exception:
                pass
        return super().nativeEvent(event_type, message)

    def closeEvent(self, event) -> None:  # noqa: N802
        # Ask before touching anything. Cancelling workers, reclaiming media, or
        # writing settings first would make a refused Quit destructive.
        running = bool(
            (self.worker and self.worker.isRunning())
            or (self.queue_worker and self.queue_worker.isRunning())
            or (self.export_worker and self.export_worker.isRunning())
        )
        if running and not self._update_shutdown:
            if not ask_confirm(
                self,
                "Quit Clipper?",
                "A job is still running. Cancel it and quit?",
                confirm="Quit",
                kind="warning",
            ):
                event.ignore()
                return
        # Past the prompt: from here, queued update signals must not launch or
        # close anything.
        self._closing = True
        if getattr(self, "_meta_dirty", False):
            self._save_clip_meta()
        self.preview_player.release_media()
        if self.pull_worker is not None and self.pull_worker.isRunning():
            self.pull_worker.cancel()
            self.pull_worker.wait(3000)
        if (
            self.llama_install_worker is not None
            and self.llama_install_worker.isRunning()
        ):
            self.llama_install_worker.cancel()
            if not self.llama_install_worker.wait(5000):
                self.llama_install_worker.terminate()
                self.llama_install_worker.wait(1000)
        self.ollama_poll_timer.stop()
        if hasattr(self, "workflow_timer"):
            self.workflow_timer.stop()
        if hasattr(self, "game_timer"):
            self.game_timer.stop()
        for dialog in self.findChildren(ClipPreviewDialog):
            dialog.close()
        if running:
            self.cancel_current()
            terminate_active_processes()
            for worker in (self.worker, self.queue_worker, self.export_worker):
                if worker and worker.isRunning() and not worker.wait(8000):
                    # Last resort after cancelling and killing FFmpeg children.
                    worker.terminate()
                    worker.wait(1000)
        if self._queue_job_id:
            self.workflow.requeue(self._queue_job_id)
            self._queue_job_id = None
        self._update_generation += 1
        pending_worker = self.pending_verify_worker
        for worker in (
            self.update_check_worker,
            self.update_download_worker,
            pending_worker,
        ):
            if worker and worker.isRunning():
                worker.requestInterruption()
                if not worker.wait(3000):
                    worker.terminate()
                    worker.wait(500)
        self.update_check_worker = None
        self.update_download_worker = None
        self.pending_verify_worker = None
        if pending_worker is not None:
            # One local load/hash may be in flight; deleting a running QThread
            # aborts the process, so only delete after it has actually stopped.
            if pending_worker.isRunning():
                pending_worker.terminate()
                pending_worker.wait(1000)
            pending_worker.deleteLater()
        if self.update_installer is not None and not self._update_shutdown:
            cleanup_download(self.update_installer)
        model = self._current_ai_model()
        if model and not self._diagnostic:
            try:
                unload_model(model, timeout=3.0)
            except Exception:
                pass
        stop_runtime()
        stop_ollama_server()
        terminate_active_processes()
        try:
            self.workflow.save()
        except WorkflowError:
            pass
        if not self._diagnostic:
            self._save_settings()
        event.accept()


def apply_theme(app: QApplication) -> None:
    load_app_fonts()
    app.setStyleSheet(
        build_stylesheet(
            toggle_off=TOGGLE_OFF_ICON,
            toggle_on=TOGGLE_ON_ICON,
            chevron_down=CHEVRON_DOWN_ICON,
            chevron_up=CHEVRON_UP_ICON,
        )
    )


def _run_self_test(report_path: str | None) -> int:
    """Verify the frozen AI/OCR runtime without opening the GUI."""

    import json

    from .detect.hud import _engine
    from .detect.signals import _yamnet_session
    from .detect.story import BUNDLED_WHISPER

    result: dict[str, object] = {"version": __version__}
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    download_root = base / "Clipper" / "models" / "huggingface"
    os.environ.setdefault("HF_HOME", str(download_root))
    local_model = (BUNDLED_WHISPER / "model.bin").is_file()
    try:
        from faster_whisper import WhisperModel

        model = WhisperModel(
            str(BUNDLED_WHISPER) if local_model else "base.en",
            device="cpu",
            compute_type="int8",
            download_root=str(download_root),
            local_files_only=local_model,
        )
        result["whisper"] = model is not None
        result["whisper_path"] = (
            str(BUNDLED_WHISPER) if local_model else "base.en (cache)"
        )
    except Exception as exc:
        result["whisper"] = False
        result["whisper_error"] = str(exc)

    try:
        result["rapidocr"] = _engine() is not None
    except Exception as exc:
        result["rapidocr"] = False
        result["rapidocr_error"] = str(exc)

    try:
        result["yamnet"] = _yamnet_session(1) is not None
    except Exception as exc:
        result["yamnet"] = False
        result["yamnet_error"] = str(exc)

    try:
        import av
        import cv2
        import onnxruntime

        result["av"] = av.__version__
        result["opencv"] = cv2.__version__
        result["onnxruntime"] = onnxruntime.__version__
        result["providers"] = onnxruntime.get_available_providers()
    except Exception as exc:
        result["runtime_error"] = str(exc)

    if report_path:
        try:
            Path(report_path).write_text(
                json.dumps(result, indent=2), encoding="utf-8"
            )
        except OSError:
            pass
    return 0 if all(result.get(key) for key in ("whisper", "rapidocr", "yamnet")) else 1


def _acquire_instance_lock(timeout: float = 8.0):
    """Hold a per-user lock so only one Clipper edits the library and queue.

    Returns the held QLockFile, or None when another live Clipper owns it.
    QLockFile records the owner's PID, so a lock left by a crash is reclaimed.

    An update relaunches the app while the previous copy is still shutting down,
    so retry briefly instead of reporting a false "already running" error.
    """

    import time

    from PySide6.QtCore import QLockFile

    from .library import app_data_dir

    try:
        folder = app_data_dir()
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return object()  # cannot create the folder: do not block startup
    lock_path = str(folder / "clipper.lock")
    lock = QLockFile(lock_path)
    # A pid-stamped lock can still be released when its owner exits.
    lock.setStaleLockTime(30_000)
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if lock.tryLock(200):
            return lock
        if lock.removeStaleLockFile():
            continue
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.25)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="clipper-desktop", description="Native Clipper desktop app")
    parser.add_argument("--input", default=None, help="folder or video to preload")
    parser.add_argument("--smoke-test", action="store_true", help="create the window and exit (CI)")
    parser.add_argument("--self-test", default=None, metavar="REPORT", help=argparse.SUPPRESS)
    parser.add_argument("--screenshot", default=None, help="save a window screenshot and exit")
    parser.add_argument("--demo-shot", default=None, help="analyze --input, save a window screenshot, exit")
    parser.add_argument("--story-test", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--story-game", default="generic", help=argparse.SUPPRESS)
    parser.add_argument("--story-model", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--story-runtime", default="auto", help=argparse.SUPPRESS)
    parser.add_argument(
        "--story-low-power", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument("--preview-test", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--preview-start", type=float, default=0.0, help=argparse.SUPPRESS)
    parser.add_argument("--preview-end", type=float, default=10.0, help=argparse.SUPPRESS)
    args, qt_args = parser.parse_known_args(argv)

    if args.self_test:
        return _run_self_test(args.self_test)

    if args.story_test:
        import json
        import tempfile

        from .config import DetectionSettings, find_ffmpeg
        from .detect.audio import analyze_wav
        from .detect.story import direct_clip
        from .ffmpeg import extract_audio, probe_media

        if not args.input:
            parser.error("--story-test requires --input")
        try:
            bins = find_ffmpeg()
            video = Path(args.input)
            info = probe_media(video, bins)
            with tempfile.TemporaryDirectory(prefix="clipper_story_test_") as raw:
                wav = extract_audio(
                    video, Path(raw) / "audio.wav", bins, threads=6, duration=info.duration
                )
                audio = analyze_wav(wav)
                clips, warnings = direct_clip(
                    video,
                    info.duration,
                    DetectionSettings(
                        ai=True,
                        ai_mode="director",
                        ai_game=args.story_game,
                        ai_runtime=args.story_runtime,
                        low_power=args.story_low_power,
                        **(
                            {"ai_model": args.story_model}
                            if args.story_model
                            else {}
                        ),
                        max_clips=6,
                    ),
                    wav,
                    audio,
                    bins,
                )
            payload = {
                "clips": [
                    {
                        "start": clip.start,
                        "end": clip.end,
                        "score": clip.score,
                        "reason": clip.reason,
                    }
                    for clip in clips
                ],
                "warnings": warnings,
            }
        except Exception as exc:
            payload = {"error": str(exc)}
            Path(args.story_test).write_text(json.dumps(payload, indent=2), encoding="utf-8")
            return 1
        finally:
            stop_runtime()
        Path(args.story_test).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return 0

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("Clipper")
    app.setOrganizationName("hatermedia")
    app.setStyle("Fusion")
    app.aboutToQuit.connect(terminate_active_processes)
    apply_theme(app)

    if args.preview_test:
        if not args.input:
            parser.error("--preview-test requires --input")
        dialog = ClipPreviewDialog(
            None,
            args.input,
            args.preview_start,
            args.preview_end,
            "Preview test",
        )
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

        def capture_preview() -> None:
            screen = app.primaryScreen()
            if screen is not None:
                screen.grabWindow(0).save(args.preview_test)
            try:
                Path(args.preview_test).with_suffix(".txt").write_text(
                    f"status={dialog.player.mediaStatus()}\n"
                    f"state={dialog.player.playbackState()}\n"
                    f"error={dialog.error_label.text()}\n",
                    encoding="utf-8",
                )
            except OSError:
                pass
            dialog.close()
            app.quit()

        QTimer.singleShot(4500, capture_preview)
        return app.exec()

    interactive = not (args.smoke_test or args.screenshot or args.demo_shot)
    instance_lock = _acquire_instance_lock() if interactive else None
    if interactive and instance_lock is None:
        show_message(
            None,
            "Clipper is already running",
            "Another Clipper window is open. Use that window so the clip library "
            "and scan queue are not edited by two copies at once.",
            kind="warning",
        )
        return 0
    window = MainWindow(initial_input=args.input, diagnostic=not interactive)
    window._instance_lock = instance_lock
    window.show()

    if args.demo_shot:
        if not args.input:
            parser.error("--demo-shot requires --input")
        window._screenshot_path = Path(args.demo_shot)
        window.set_input(args.input, scan=True)
        QTimer.singleShot(250, window.analyze)
    elif args.smoke_test:
        QTimer.singleShot(250, app.quit)
    elif args.screenshot:
        def capture() -> None:
            window.grab().save(args.screenshot)
            app.quit()

        QTimer.singleShot(900, capture)
    if not interactive:
        # A diagnostic instance deliberately skips the instance lock so it can
        # run next to the interactive app. Its throwaway storage is cleaned up
        # only after the event loop has finished with the window.
        app.aboutToQuit.connect(lambda: _cleanup_diagnostic_dir(window))
    return app.exec()


def _cleanup_diagnostic_dir(window: "MainWindow") -> None:
    folder = getattr(window, "_diagnostic_dir", None)
    if folder is None:
        return
    window._diagnostic_dir = None
    try:
        shutil.rmtree(folder, ignore_errors=True)
    except OSError:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
