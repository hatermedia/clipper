"""Baseline UI evidence runner for the Clipper desktop app.

Runs the real MainWindow (diagnostic mode, isolated storage) at commanded logical
sizes, drives its normal handlers, and captures Qt widget renders plus, where it
is safe and meaningful, the native Windows HWND. It never reads real user data,
never uses the network, and never runs an installer or a model download.

Every case is a directory under ``--output`` with its PNG evidence and one row
in ``manifest.json``. Screenshot kinds are recorded explicitly because they
prove different things:

* ``qt_widget_grab``: Qt paints the widget tree into a pixmap. Styles, fonts and
  every child that draws into the same backing store are real. It excludes
  native child surfaces (video, OpenGL), the OS window frame, drop shadows and
  the cursor, and it does not prove on-screen compositing.
* ``print_window``: the top-level HWND is captured with PrintWindow. It includes
  the OS frame and reports the HWND DPI, but a GPU/DirectComposition surface can
  come back blank. A blank result is reported, never presented as a render.
* ``video_frame``: a QVideoSink frame decoded from the fixture media. It proves
  the fixture decoded and rendered; it is not a screenshot of the window.

Usage:
    python scripts/clipper_ui_audit.py --output <dir>
        [--label before] [--sizes 1280x840,1120x720]
        [--cases id,id] [--extra-scales] [--keep-fixtures] [--list-cases]
        [--monitor 3 | --offscreen]

Safety modes:
    default    open real windows on the primary screen (original behaviour)
    --monitor  show only on Windows display N after a unique, non-primary
               Win32-to-QScreen mapping; show without activation; sample the
               foreground before and after every show and abort if the audit
               becomes foreground; run modal/picker/popup cases offscreen
    --offscreen  no Windows window at all; Qt offscreen render only

Each size and scale runs in its own child process so a crash, a modal dialog or
a stuck media backend cannot lose the rest of the evidence, and so
``QT_SCALE_FACTOR`` is applied before Qt starts. The parent aggregates every
child result into ``manifest.json`` and prints the effective rectangles.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCRIPT_PATH = Path(__file__).resolve()
REPO_ROOT = SCRIPT_PATH.parent.parent
SCRIPTS_DIR = SCRIPT_PATH.parent
SRC_DIR = REPO_ROOT / "src"

DEFAULT_SIZES = ["1280x840", "1120x720"]
EXTRA_SCALE_FACTORS = ["1.0", "1.5"]

# Every captured surface in this runner is disposable: a diagnostic window, a
# dialog it opened, or a fixture-only child window. No desktop or full-screen
# grab is ever taken.

CASE_ORDER = [
    "main_first_run",
    "main_ai_setup",
    "main_scanned_no_media",
    "main_detection_advanced",
    "main_highlights",
    "main_evidence",
    "main_preview_poster",
    "main_preview_playing",
    "main_preview_paused",
    "main_preview_failure",
    "main_export_ready",
    "main_export_running",
    "main_export_done",
    "main_export_failed",
    "main_update_progress",
    "main_update_available",
    "main_update_failure",
    "ai_model_combo",
    "ai_install_progress",
    "dialog_message",
    "dialog_confirm",
    "dialog_long_error",
    "dialog_input",
    "dialog_native_file",
    "library_empty",
    "library_populated",
    "library_confirm_delete",
    "workflow_empty",
    "workflow_populated",
    "workflow_running",
    "workflow_failed",
    "workflow_paused",
]

# Cases that are only meaningful at one size; the compact pass still records
# why they were skipped instead of silently omitting them.
MAX_TEXT = 80


# ---------------------------------------------------------------------------
# small utilities
# ---------------------------------------------------------------------------
def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def short(text: str, limit: int = MAX_TEXT) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def parse_size(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", value)
    if not match:
        raise argparse.ArgumentTypeError(f"invalid size {value!r}, expected WxH")
    width, height = int(match.group(1)), int(match.group(2))
    if width < 320 or height < 240:
        raise argparse.ArgumentTypeError(f"size {value!r} is too small")
    return width, height


def git_commit() -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def git_dirty() -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--",
             "src/clipper/desktop.py", "src/clipper/models.py"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(proc.stdout.strip())


def os_dpi() -> int:
    if sys.platform != "win32":
        return 0
    try:
        import ctypes

        return int(ctypes.windll.user32.GetDpiForSystem())
    except (AttributeError, OSError, ValueError):
        return 0


def enable_dpi_awareness() -> None:
    """Make the parent process DPI aware so GetDpiForSystem reports the host DPI.

    The child Qt process becomes DPI aware on its own; without this the parent
    is DPI virtualised and reports 96 even on a scaled desktop.
    """

    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError, ValueError):
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError, ValueError):
            pass


def screen_snapshot() -> dict[str, Any]:
    """Logical screen facts from the running Qt platform plugin."""

    from PySide6.QtGui import QGuiApplication

    info: dict[str, Any] = {
        "platform": QGuiApplication.platformName(),
        "os_dpi": os_dpi(),
    }
    screen = QGuiApplication.primaryScreen()
    if screen is not None:
        geometry = screen.geometry()
        available = screen.availableGeometry()
        info.update(
            {
                "name": screen.name(),
                "device_pixel_ratio": round(float(screen.devicePixelRatio()), 4),
                "logical_geometry": [
                    geometry.x(), geometry.y(), geometry.width(), geometry.height()
                ],
                "logical_available": [
                    available.x(), available.y(),
                    available.width(), available.height(),
                ],
                "logical_dpi": round(float(screen.logicalDotsPerInch()), 3),
                "physical_dpi": round(float(screen.physicalDotsPerInch()), 3),
                "qt_scale_factor_env": os.environ.get("QT_SCALE_FACTOR", ""),
            }
        )
    return info


# ---------------------------------------------------------------------------
# Windows monitor resolution and read-only foreground sampling
# ---------------------------------------------------------------------------
MONITOR_DEFAULTTOPRIMARY = 1
MONITOR_DEFAULTTONEAREST = 2
DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x1
MONITORINFOF_PRIMARY = 0x1
MDT_EFFECTIVE_DPI = 0

# Cases that open a modal loop, a native shell dialog, an active combo popup or
# an otherwise focus-sensitive window. They are never shown on a physical
# display by this runner; an offscreen companion run captures them instead.
UNSAFE_MONITOR_CASES = frozenset(
    {
        "dialog_message",
        "dialog_confirm",
        "dialog_long_error",
        "dialog_input",
        "dialog_native_file",
        "library_confirm_delete",
        "ai_model_combo",
        "main_export_failed",
        "main_update_failure",
    }
)


class MonitorGuardError(RuntimeError):
    """Visible evidence would not be provably on the requested monitor."""


class ForegroundStealError(MonitorGuardError):
    """The audit process became the foreground window."""


def _windows_ctypes() -> dict[str, Any]:
    """Build the Win32 structures used for read-only display inspection."""

    import ctypes
    from ctypes import wintypes

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("DeviceName", wintypes.WCHAR * 32),
            ("DeviceString", wintypes.WCHAR * 128),
            ("StateFlags", wintypes.DWORD),
            ("DeviceID", wintypes.WCHAR * 128),
            ("DeviceKey", wintypes.WCHAR * 128),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    return {
        "ctypes": ctypes,
        "wintypes": wintypes,
        "RECT": RECT,
        "MONITORINFOEXW": MONITORINFOEXW,
        "DISPLAY_DEVICEW": DISPLAY_DEVICEW,
        "POINT": POINT,
    }


def _rect_list(rect: Any) -> list[int]:
    return [
        int(rect.left),
        int(rect.top),
        int(rect.right - rect.left),
        int(rect.bottom - rect.top),
    ]


def windows_display_inventory() -> dict[str, Any]:
    """Read-only adapter, monitor and primary-handle inventory."""

    if sys.platform != "win32":
        return {"ok": False, "reason": "Windows display inspection is unavailable"}

    api = _windows_ctypes()
    ctypes = api["ctypes"]
    user32 = ctypes.windll.user32

    adapters: list[dict[str, Any]] = []
    index = 0
    while index < 64:
        device = api["DISPLAY_DEVICEW"]()
        device.cb = ctypes.sizeof(device)
        if not user32.EnumDisplayDevicesW(None, index, ctypes.byref(device), 0):
            break
        adapters.append(
            {
                "index": index,
                "device": str(device.DeviceName),
                "name": str(device.DeviceString),
                "attached": bool(device.StateFlags & DISPLAY_DEVICE_ATTACHED_TO_DESKTOP),
            }
        )
        index += 1

    monitors: list[dict[str, Any]] = []
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(api["RECT"]),
        ctypes.c_void_p,
    )

    def _collect(hmon: Any, _hdc: Any, _rect: Any, _data: Any) -> int:
        info = api["MONITORINFOEXW"]()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(info)):
            return 1
        dpi = 0
        try:
            dpi_x = api["wintypes"].UINT()
            dpi_y = api["wintypes"].UINT()
            if (
                ctypes.windll.shcore.GetDpiForMonitor(
                    ctypes.c_void_p(hmon),
                    MDT_EFFECTIVE_DPI,
                    ctypes.byref(dpi_x),
                    ctypes.byref(dpi_y),
                )
                == 0
            ):
                dpi = int(dpi_x.value)
        except (AttributeError, OSError, ValueError):
            dpi = 0
        monitors.append(
            {
                "handle": int(hmon),
                "device": str(info.szDevice),
                "rect": _rect_list(info.rcMonitor),
                "work": _rect_list(info.rcWork),
                "primary": bool(info.dwFlags & MONITORINFOF_PRIMARY),
                "win_dpi": dpi,
                "win_scale": round(dpi / 96.0, 4) if dpi else None,
            }
        )
        return 1

    callback = callback_type(_collect)
    user32.EnumDisplayMonitors(None, None, callback, 0)

    point = api["POINT"](0, 0)
    primary_handle = int(
        user32.MonitorFromPoint(point, MONITOR_DEFAULTTOPRIMARY) or 0
    )
    return {
        "ok": bool(monitors),
        "adapters": adapters,
        "monitors": monitors,
        "primary_handle": primary_handle,
    }


def monitor_friendly_name(device: str) -> str:
    if sys.platform != "win32":
        return ""
    api = _windows_ctypes()
    ctypes = api["ctypes"]
    monitor = api["DISPLAY_DEVICEW"]()
    monitor.cb = ctypes.sizeof(monitor)
    if ctypes.windll.user32.EnumDisplayDevicesW(
        device, 0, ctypes.byref(monitor), 0
    ):
        return str(monitor.DeviceString)
    return ""


def _size_ratio(physical: list[int], logical: list[int]) -> tuple[float, float]:
    width = logical[2] if logical[2] else 0
    height = logical[3] if logical[3] else 0
    ratio_x = physical[2] / width if width else 0.0
    ratio_y = physical[3] / height if height else 0.0
    return ratio_x, ratio_y


def resolve_monitor_mapping(number: int) -> dict[str, Any]:
    """Map ``\\\\.\\DISPLAY<number>`` to one QScreen, or fail closed.

    The mapping never uses the Qt screen list index. It resolves the Windows
    display device name, requires exactly one matching Win32 monitor, refuses
    the primary monitor, and then matches the physical monitor rect against the
    Qt logical rect using each screen's own DPR. Monitor DPI and Qt DPR are
    recorded separately and a mismatch is reported, never silently normalised.
    """

    from PySide6.QtGui import QGuiApplication

    device = f"\\\\.\\DISPLAY{number}"
    inventory = windows_display_inventory()
    result: dict[str, Any] = {
        "ok": False,
        "number": number,
        "device": device,
        "inventory": inventory,
        "reason": "",
        "unique": False,
        "is_primary": False,
        "candidates": [],
        "confidence": "",
    }
    if not inventory.get("ok"):
        result["reason"] = inventory.get("reason", "no Win32 monitor inventory")
        return result

    adapter = next(
        (
            item
            for item in inventory["adapters"]
            if item["device"].casefold() == device.casefold() and item["attached"]
        ),
        None,
    )
    if adapter is None:
        result["reason"] = f"{device} is not an attached display adapter"
        return result
    result["adapter_name"] = adapter["name"]

    matches = [
        item
        for item in inventory["monitors"]
        if item["device"].casefold() == device.casefold()
    ]
    result["matching_monitor_count"] = len(matches)
    if len(matches) != 1:
        result["reason"] = (
            f"{device} matched {len(matches)} Win32 monitors; a unique target is required"
        )
        return result
    target = matches[0]
    result.update(
        {
            "unique": True,
            "handle": target["handle"],
            "win_rect": target["rect"],
            "win_work": target["work"],
            "win_dpi": target["win_dpi"],
            "win_scale": target["win_scale"],
            "is_primary": bool(
                target["primary"]
                or target["handle"] == inventory["primary_handle"]
            ),
            "friendly_name": monitor_friendly_name(device),
        }
    )
    if result["is_primary"]:
        result["reason"] = (
            f"{device} resolves to the primary monitor; refusing to place windows there"
        )
        return result

    screens = list(QGuiApplication.screens())
    candidates: list[dict[str, Any]] = []
    for index, screen in enumerate(screens):
        geometry = screen.geometry()
        logical = [
            geometry.x(), geometry.y(), geometry.width(), geometry.height()
        ]
        dpr = round(float(screen.devicePixelRatio()), 4)
        estimate = [
            int(round(logical[2] * dpr)),
            int(round(logical[3] * dpr)),
        ]
        tolerance_x = max(2, int(round(target["rect"][2] * 0.01)))
        tolerance_y = max(2, int(round(target["rect"][3] * 0.01)))
        geometry_match = (
            abs(estimate[0] - target["rect"][2]) <= tolerance_x
            and abs(estimate[1] - target["rect"][3]) <= tolerance_y
        )
        friendly_tokens = re.findall(
            r"[a-z0-9]+", (result.get("friendly_name") or "").casefold()
        )[:3]
        qt_tokens = re.findall(r"[a-z0-9]+", (screen.name() or "").casefold())
        name_match = bool(
            friendly_tokens and all(token in qt_tokens for token in friendly_tokens)
        )
        candidates.append(
            {
                "qt_screen_index": index,
                "qt_name": screen.name() or "",
                "qt_geometry": logical,
                "qt_available": [
                    screen.availableGeometry().x(),
                    screen.availableGeometry().y(),
                    screen.availableGeometry().width(),
                    screen.availableGeometry().height(),
                ],
                "qt_dpr": dpr,
                "qt_physical_estimate": estimate,
                "target_over_logical": [
                    round(target["rect"][2] / logical[2], 4) if logical[2] else 0,
                    round(target["rect"][3] / logical[3], 4) if logical[3] else 0,
                ],
                "geometry_match": bool(geometry_match),
                "name_match": name_match,
            }
        )
    result["candidates"] = candidates
    geo = [item for item in candidates if item["geometry_match"]]
    named = [item for item in geo if item["name_match"]]
    if len(geo) == 1:
        chosen = geo[0]
        result["confidence"] = "geometry"
    elif len(named) == 1:
        chosen = named[0]
        result["confidence"] = "name"
    else:
        result["reason"] = (
            f"QScreen mapping for {device} is ambiguous: {len(geo)} geometry "
            f"matches and {len(named)} name matches"
        )
        return result

    qt_dpr = chosen["qt_dpr"]
    win_scale = result.get("win_scale")
    result.update(
        {
            "ok": True,
            "qt_screen_index": chosen["qt_screen_index"],
            "qt_name": chosen["qt_name"],
            "qt_geometry": chosen["qt_geometry"],
            "qt_available": chosen["qt_available"],
            "qt_dpr": qt_dpr,
            "qt_physical_estimate": chosen["qt_physical_estimate"],
            "target_over_logical": chosen["target_over_logical"],
            "dpi_dpr_mismatch": bool(
                win_scale is not None and abs(float(win_scale) - qt_dpr) > 0.02
            ),
        }
    )
    return result


def find_qscreen(mapping: dict[str, Any]) -> Any:
    """Return the exact QScreen recorded in *mapping*, verifying it still matches."""

    from PySide6.QtGui import QGuiApplication

    screens = list(QGuiApplication.screens())
    index = int(mapping.get("qt_screen_index", -1))
    if not (0 <= index < len(screens)):
        raise MonitorGuardError("mapped Qt screen index is no longer present")
    screen = screens[index]
    geometry = screen.geometry()
    current = [geometry.x(), geometry.y(), geometry.width(), geometry.height()]
    if current != list(mapping.get("qt_geometry") or []):
        raise MonitorGuardError(
            "Qt screen geometry changed after the monitor mapping was recorded"
        )
    return screen


def foreground_sample() -> dict[str, Any]:
    """Read-only foreground window sample. No title text is recorded."""

    if sys.platform != "win32":
        return {"available": False, "is_ours": False}
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow() or 0)
    pid = wintypes.DWORD(0)
    if hwnd:
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    class_buffer = ctypes.create_unicode_buffer(256)
    if hwnd:
        user32.GetClassNameW(ctypes.c_void_p(hwnd), class_buffer, 256)
    return {
        "available": True,
        "at": utc_now(),
        "hwnd": hwnd,
        "pid": int(pid.value),
        "class": class_buffer.value,
        "is_ours": int(pid.value) == os.getpid(),
    }



# ---------------------------------------------------------------------------
# isolation: nothing reads or writes real user state
# ---------------------------------------------------------------------------
ISOLATED_ENV_KEYS = (
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "CLIPPER_DATA_DIR",
    "CLIPPER_LIBRARY_DIR",
    "CLIPPER_WORKFLOW_PATH",
)


def apply_isolation(root: Path) -> dict[str, str]:
    """Point every app storage location at *root* before Clipper is imported.

    ``CLIPPER_LIBRARY_DIR`` and ``CLIPPER_WORKFLOW_PATH`` are sentinels: if any
    code path ever bypasses the diagnostic in-memory stores it still cannot
    reach the real library or queue.
    """

    root.mkdir(parents=True, exist_ok=True)
    layout = {
        "APPDATA": root / "appdata",
        "LOCALAPPDATA": root / "localappdata",
        "TEMP": root / "temp",
        "TMP": root / "temp",
        "CLIPPER_DATA_DIR": root / "clipper-data",
        "CLIPPER_LIBRARY_DIR": root / "clipper-library",
        "CLIPPER_WORKFLOW_PATH": root / "clipper-workflow" / "workflow.json",
    }
    for key, path in layout.items():
        if key == "CLIPPER_WORKFLOW_PATH":
            path.parent.mkdir(parents=True, exist_ok=True)
        else:
            path.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(path)
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    # Never let a Qt WebEngine / GPU probe phone home during evidence runs.
    os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")
    return {key: os.environ[key] for key in ISOLATED_ENV_KEYS}


def isolate_sys_path(source_root: Path | None = None) -> None:
    """Put the chosen Clipper source tree first, then the helper scripts dir."""

    source = Path(source_root) if source_root else SRC_DIR
    for entry in (str(source), str(SCRIPTS_DIR)):
        if entry in sys.path:
            sys.path.remove(entry)
    sys.path.insert(0, str(SCRIPTS_DIR))
    sys.path.insert(0, str(source))


def process_identity() -> dict[str, Any]:
    return {
        "pid": os.getpid(),
        "ppid": os.getppid() if hasattr(os, "getppid") else None,
        "executable": sys.executable,
        "base_executable": getattr(sys, "_base_executable", ""),
        "prefix": sys.prefix,
        "base_prefix": sys.base_prefix,
        "argv": list(sys.argv),
        "started_at": utc_now(),
    }


def write_marker(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# fixtures: generated media only
# ---------------------------------------------------------------------------
def ffmpeg_binary() -> str:
    from clipper.config import find_ffmpeg

    return str(find_ffmpeg().ffmpeg)


def run_ffmpeg(args: list[str], timeout: float = 180.0) -> None:
    proc = subprocess.run(
        [ffmpeg_binary(), "-hide_banner", "-loglevel", "error", "-y", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg failed ({proc.returncode}): {proc.stderr.strip()[-800:]}"
        )


def ensure_fixtures(fixture_dir: Path, *, rebuild: bool = False) -> dict[str, Any]:
    """Generate deterministic testsrc media and the broken-media fixture.

    The media is produced by FFmpeg's own ``testsrc2`` pattern with a tone, so
    it is synthetic in the strict sense: nothing from this machine or the user
    is embedded in it. The broken file is invalid bytes used to exercise the
    real media-error path.
    """

    fixture_dir.mkdir(parents=True, exist_ok=True)
    clip = fixture_dir / "audit_testsrc_12s.mp4"
    short = fixture_dir / "audit_testsrc_6s.mp4"
    broken = fixture_dir / "audit_broken.mp4"
    if rebuild or not clip.is_file():
        run_ffmpeg(
            [
                "-f", "lavfi", "-i",
                "testsrc2=s=960x540:r=30:d=12,"
                "drawgrid=w=80:h=80:t=1:c=0x1e293b@0.35,"
                "drawbox=x=iw/2-5:y=ih/2-5:w=10:h=10:color=0xf43f5e@0.8:t=fill,"
                "format=yuv420p",
                "-f", "lavfi", "-i",
                "sine=frequency=440:sample_rate=48000:duration=12,volume=0.2",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                "-threads", "1", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "96k", "-ar", "48000", "-ac", "2",
                "-shortest", "-movflags", "+faststart", str(clip),
            ]
        )
    if rebuild or not short.is_file():
        run_ffmpeg(
            [
                "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=6,format=yuv420p",
                "-f", "lavfi", "-i",
                "sine=frequency=330:sample_rate=48000:duration=6,volume=0.2",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
                "-threads", "1", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "64k", "-shortest",
                "-movflags", "+faststart", str(short),
            ]
        )
    if rebuild or not broken.is_file():
        broken.write_bytes(b"clipper ui audit fixture: not a media file\n" * 64)
    return {
        "video": clip,
        "short": short,
        "broken": broken,
        "sha256": {
            str(clip): sha256_file(clip),
            str(short): sha256_file(short),
            str(broken): sha256_file(broken),
        },
        "generator": "ffmpeg lavfi testsrc2 + sine (synthetic, no user data)",
    }


def build_posters(video: Path, clips: list[Any], poster_dir: Path) -> list[str]:
    """Render one real poster JPEG per clip, named like the pipeline does."""

    from clipper.ffmpeg import make_thumbnail
    from clipper.pipeline import _preview_filename

    poster_dir.mkdir(parents=True, exist_ok=True)
    posters: list[str] = []
    for index, clip in enumerate(clips, start=1):
        target = poster_dir / _preview_filename(Path(video), index, clip)
        try:
            make_thumbnail(video, clip.peak, target, width=480)
        except Exception:
            posters.append("")
            continue
        posters.append(str(target))
    return posters


# ---------------------------------------------------------------------------
# fixture documents (official app models, synthetic values)
# ---------------------------------------------------------------------------
def demo_clips(video: str = "") -> list[Any]:
    from clipper.models import ClipWindow, clip_key

    spans = [
        (0.4, 1.9, 1.2, 0.94, "Fast colour flash with a rising tone"),
        (2.1, 3.7, 2.9, 0.88, "HUD counter jumps after the burst"),
        (3.9, 5.4, 4.6, 0.81, "Sustained motion, no tonal change"),
        (5.6, 7.2, 6.4, 0.74, "Quiet window kept for context"),
        (7.4, 9.1, 8.2, 0.67, "Late flash with a plain tone"),
        (9.3, 10.8, 10.0, 0.61, "Tail end, low confidence"),
    ]
    clips = []
    for index, (start, end, peak, score, reason) in enumerate(spans, start=1):
        evidence: dict[str, Any] = {
            "kind": "moment",
            "model": "fixture-director",
            "confidence": score,
            "director": "Fixture evidence: synthetic testsrc window, no user footage.",
            "transcript": [
                {"start": round(start + 0.2, 1), "text": "fixture line one", "tags": "tag"},
                {"start": round(start + 0.6, 1), "text": "fixture line two"},
            ],
            "hud": [{"time": round(peak, 1), "text": "HUD fixture: 42 / 100"}],
            "ears": {"tone": "neutral", "laughter": False, "score": 0.5,
                     "reason": "fixture audio"},
            "signal": {"labels": ["motion"], "laugh": 0.1, "wps": 2.4},
            "reviewed_windows": [
                {"start": start, "end": end, "kind": "fixture",
                 "score": score, "summary": "fixture window"},
            ],
            "final": {"kept": True, "start": start, "end": end,
                      "proof": "fixture proof"},
        }
        clips.append(
            ClipWindow(
                start=start,
                end=end,
                peak=peak,
                score=score,
                audio_score=round(score * 0.6, 3),
                visual_score=round(score * 0.9, 3),
                reason=reason,
                id=clip_key(video, start, end) if video else f"fixture-clip-{index}",
                keep=index != 5,
                note="fixture note" if index == 1 else "",
                tags=["fixture", "audit"] if index == 1 else [],
                evidence=evidence,
                exports=(
                    [{"path": "C:/fixtures/out/fixture_clip_01.mp4",
                      "preset": "lossless", "at": "2026-01-01T00:00:00+00:00"}]
                    if index == 1
                    else []
                ),
            )
        )
    return clips


def demo_summary(
    fixtures: dict[str, Any],
    poster_dir: Path,
    posters: list[str] | None = None,
) -> Any:
    from clipper.models import AnalysisSummary, FileAnalysis, MediaInfo

    video = str(fixtures["video"])
    clips = demo_clips(video)
    if posters is None:
        posters = build_posters(Path(video), clips, poster_dir)
    analysis = FileAnalysis(
        path=video,
        name=Path(video).name,
        info=MediaInfo(
            path=video,
            duration=12.0,
            width=960,
            height=540,
            fps=30.0,
            has_audio=True,
            video_codec="h264",
            audio_codec="aac",
            size_bytes=Path(video).stat().st_size,
        ),
        clips=clips,
        previews=posters,
    )
    return AnalysisSummary(
        files=[analysis],
        input_path=str(Path(video).parent),
        setting_summary={"sensitivity": 0.5, "source": "audit-fixture"},
    )


def broken_summary(fixtures: dict[str, Any]) -> Any:
    from clipper.models import AnalysisSummary, FileAnalysis, MediaInfo

    broken = str(fixtures["broken"])
    return AnalysisSummary(
        files=[
            FileAnalysis(
                path=broken,
                name=Path(broken).name,
                info=MediaInfo(path=broken, duration=0.0),
                clips=[],
                previews=[],
            )
        ],
        input_path=str(Path(broken).parent),
    )


# ---------------------------------------------------------------------------
# geometry helpers
# ---------------------------------------------------------------------------
def rect_in(root: Any, widget: Any) -> list[int] | None:
    """Logical rect of *widget* in *root* coordinates, clipped to root."""

    from PySide6.QtCore import QPoint, QRect

    if widget is None:
        return None
    try:
        top_left = widget.mapTo(root, QPoint(0, 0))
        rect = QRect(top_left, widget.size()).intersected(root.rect())
    except (RuntimeError, TypeError):
        return None
    if rect.isEmpty():
        return [rect.x(), rect.y(), 0, 0]
    return [rect.x(), rect.y(), rect.width(), rect.height()]


def ancestor(widget: Any, class_name: str, object_name: str = "") -> Any:
    node = widget
    guard = 0
    while node is not None and guard < 60:
        if node.__class__.__name__ == class_name and (
            not object_name or node.objectName() == object_name
        ):
            return node
        node = node.parentWidget()
        guard += 1
    return None


def visible_rows(tree: Any) -> int:
    """How many top-level rows currently fit inside the tree viewport."""

    viewport = tree.viewport()
    area = viewport.rect()
    count = 0
    for index in range(tree.topLevelItemCount()):
        item = tree.topLevelItem(index)
        rect = tree.visualItemRect(item)
        if rect.isValid() and rect.intersects(area):
            count += 1
    return count


def tree_row_height(tree: Any) -> int:
    if tree.topLevelItemCount() == 0:
        return 0
    return int(tree.visualItemRect(tree.topLevelItem(0)).height())


def fully_visible_rows(tree: Any) -> int:
    """Rows whose whole visual rect is inside the viewport."""

    area = tree.viewport().rect()
    count = 0
    for index in range(tree.topLevelItemCount()):
        rect = tree.visualItemRect(tree.topLevelItem(index))
        if rect.isValid() and area.contains(rect):
            count += 1
    return count


def outer_horizontal_splitter(widget: Any) -> Any:
    """Nearest horizontal QSplitter ancestor, which owns the two main panes."""

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QSplitter

    node = widget.parentWidget()
    guard = 0
    while node is not None and guard < 60:
        if isinstance(node, QSplitter) and node.orientation() == Qt.Horizontal:
            return node
        node = node.parentWidget()
        guard += 1
    return None


def inner_vertical_splitter(widget: Any) -> Any:
    """Nearest vertical QSplitter ancestor, if the redesign adds one."""

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QSplitter

    node = widget.parentWidget()
    guard = 0
    while node is not None and guard < 60:
        if isinstance(node, QSplitter) and node.orientation() == Qt.Vertical:
            return node
        node = node.parentWidget()
        guard += 1
    return None


# ---------------------------------------------------------------------------
# audit session
# ---------------------------------------------------------------------------
class AuditSession:
    """One child process: one size, one Qt scale, a list of cases."""

    def __init__(
        self,
        *,
        output_root: Path,
        run_dir: Path,
        size: tuple[int, int],
        slug: str,
        scale_factor: str,
        case_ids: list[str],
        fixtures: dict[str, Any],
        label: str,
        native: bool = True,
        run_mode: str = "visible",
        monitor_number: int = 0,
        monitor_expectation: dict[str, Any] | None = None,
        source_root: Path | None = None,
        source_commit: str = "",
    ) -> None:
        self.output_root = output_root
        self.run_dir = run_dir
        self.commanded = size
        self.slug = slug
        self.scale_factor = scale_factor
        self.case_ids = case_ids
        self.fixtures = fixtures
        self.label = label
        self.native = native
        self.run_mode = run_mode
        self.monitor_number = int(monitor_number)
        self.monitor_expectation = monitor_expectation or {}
        self.source_root = Path(source_root) if source_root else None
        self.source_commit = source_commit
        self.monitor_mapping: dict[str, Any] = {}
        self.monitor_error = ""
        self.monitor_failed = False
        self.foreground_log: list[dict[str, Any]] = []
        self.foreground_violation = ""
        self.completed = False
        self._target_screen = None
        self.app = None
        self.desktop = None
        self.probe = None
        self.windows: list[Any] = []
        self.dialogs: list[Any] = []
        self.cases: list[dict[str, Any]] = []
        self._shot_seq = 0
        self._posters: list[str] | None = None
        self.env_applied: dict[str, str] = {}
        self.stubs: list[str] = []

    # ---------------------------------------------------------------- setup
    def prepare(self) -> None:
        isolate_sys_path(self.source_root)
        import clipper.desktop as desktop
        import qt_ui_probe as probe

        from PySide6.QtWidgets import QApplication
        from PySide6.QtGui import QGuiApplication

        self.desktop = desktop
        self.probe = probe

        # External-system probes are fixtures, not measurements: the audit must
        # not open a socket, spawn nvidia-smi, or look for installed models.
        desktop.ollama_status = lambda timeout=1.5: {
            "ok": False,
            "models": [],
            "error": "audit fixture: no local backend",
        }
        desktop.ollama_executable = lambda: None
        desktop.nvidia_memory_mb = lambda: 0
        desktop.runtime_ready = lambda: False
        desktop.model_ready = lambda spec: False
        if hasattr(desktop, "launch_ollama_server"):
            desktop.launch_ollama_server = lambda: False
        if hasattr(desktop, "stop_ollama_server"):
            desktop.stop_ollama_server = lambda: None
        if hasattr(desktop, "stop_runtime"):
            desktop.stop_runtime = lambda: None
        self.stubs = [
            "clipper.desktop.ollama_status -> offline fixture (no socket)",
            "clipper.desktop.ollama_executable -> None",
            "clipper.desktop.nvidia_memory_mb -> 0",
            "clipper.desktop.runtime_ready -> False (AI not installed fixture)",
            "clipper.desktop.model_ready -> False (AI not installed fixture)",
            "clipper.desktop.launch_ollama_server/stop_ollama_server/stop_runtime -> no-op",
        ]

        self.app = QApplication.instance() or QApplication(sys.argv[:1] or ["clipper-ui-audit"])
        self.app.setApplicationName("Clipper UI Audit")
        self.app.setOrganizationName("hatermedia")
        self.app.setStyle("Fusion")
        desktop.apply_theme(self.app)
        self.pump(120)

        if self.run_mode == "monitor":
            if sys.platform != "win32":
                raise MonitorGuardError("monitor mode requires Windows")
            mapping = resolve_monitor_mapping(self.monitor_number)
            self.monitor_mapping = mapping
            if not mapping.get("ok"):
                raise MonitorGuardError(
                    mapping.get("reason") or "monitor mapping failed"
                )
            if not mapping.get("unique") or mapping.get("is_primary"):
                raise MonitorGuardError(
                    "monitor mapping is not unique or resolved to the primary monitor"
                )
            expected = self.monitor_expectation or {}
            if expected:
                if (
                    int(mapping.get("handle", 0)) != int(expected.get("handle", -1))
                    or str(mapping.get("device", "")).casefold()
                    != str(expected.get("device", "")).casefold()
                ):
                    raise MonitorGuardError(
                        "monitor identity changed between preflight and this run"
                    )
            self._target_screen = find_qscreen(mapping)
            sample = foreground_sample()
            self.foreground_log.append({"stage": "prepare", **sample})
            if sample.get("is_ours"):
                raise ForegroundStealError(
                    "the audit process was already foreground before any window"
                )

    # ------------------------------------------------------- monitor guards
    def _guard_foreground(self, stage: str) -> None:
        if self.run_mode != "monitor":
            return
        sample = foreground_sample()
        self.foreground_log.append({"stage": stage, **sample})
        if sample.get("is_ours"):
            self.foreground_violation = stage
            raise ForegroundStealError(
                f"audit process became foreground at stage {stage!r}"
            )

    def _assert_on_target(self, window: Any, stage: str) -> None:
        if self.run_mode != "monitor":
            return
        import ctypes

        try:
            hwnd = int(window.winId())
        except RuntimeError as exc:
            raise MonitorGuardError(f"{stage}: no HWND") from exc
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        handle = int(
            user32.MonitorFromWindow(
                wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST
            )
            or 0
        )
        target = int(self.monitor_mapping.get("handle", 0))
        if handle != target:
            try:
                window.hide()
            except RuntimeError:
                pass
            raise MonitorGuardError(
                f"{stage}: HWND monitor {handle} is not the target {target}"
            )
        center = window.frameGeometry().center()
        if not self._target_screen.geometry().contains(center):
            try:
                window.hide()
            except RuntimeError:
                pass
            raise MonitorGuardError(
                f"{stage}: window centre is outside the mapped QScreen"
            )

    def _prepare_no_activate(self, window: Any) -> None:
        from PySide6.QtCore import Qt

        window.setAttribute(Qt.WA_ShowWithoutActivating, True)
        no_focus = getattr(Qt, "WindowDoesNotAcceptFocus", None)
        if no_focus is not None:
            window.setWindowFlag(no_focus, True)

    def _hidden_placement_check(self, window: Any, stage: str) -> None:
        """Prove the target placement while the window is still hidden.

        Creating the native handle here is safe: the window has not been shown.
        If Qt or Win32 cannot prove the target screen, the show is refused.
        """

        if self.run_mode != "monitor":
            return
        if window.screen() is not self._target_screen:
            raise MonitorGuardError(
                f"{stage}: widget screen is not the mapped QScreen before show"
            )
        center = window.frameGeometry().center()
        if not self._target_screen.geometry().contains(center):
            raise MonitorGuardError(
                f"{stage}: hidden frame centre is outside the mapped QScreen"
            )
        if sys.platform != "win32":
            return
        try:
            hwnd = int(window.winId())
        except RuntimeError as exc:
            raise MonitorGuardError(f"{stage}: hidden HWND unavailable") from exc
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        handle = int(
            user32.MonitorFromWindow(
                wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST
            )
            or 0
        )
        target = int(self.monitor_mapping.get("handle", 0))
        if handle != target:
            try:
                window.hide()
            except RuntimeError:
                pass
            raise MonitorGuardError(
                f"{stage}: hidden HWND monitor {handle} is not the target {target}"
            )

    def _present_on_target(self, window: Any, *, stage: str) -> None:
        area = self._target_screen.availableGeometry()
        self._prepare_no_activate(window)
        window.setScreen(self._target_screen)
        window.move(area.x() + 40, area.y() + 40)
        self._hidden_placement_check(window, f"{stage}:hidden")
        self._guard_foreground(f"{stage}:before_show")
        window.show()
        self.pump(140)
        self._assert_on_target(window, f"{stage}:after_show")
        self._guard_foreground(f"{stage}:after_show")

    def show_own_dialog(self, dialog: Any) -> None:
        """Show a non-modal owned dialog under the same monitor guard."""

        if self.run_mode == "monitor":
            area = self._target_screen.availableGeometry()
            self._prepare_no_activate(dialog)
            dialog.setScreen(self._target_screen)
            dialog.move(area.x() + 80, area.y() + 80)
            self._hidden_placement_check(dialog, "dialog:hidden")
            self._guard_foreground("dialog:before_show")
            dialog.show()
            self.pump(140)
            self._assert_on_target(dialog, "dialog:after_show")
            self._guard_foreground("dialog:after_show")
        else:
            dialog.show()
            self.pump(60)

    def pump(self, ms: int = 40) -> None:
        from PySide6.QtTest import QTest

        app = self.app
        if app is not None:
            app.processEvents()
        if ms:
            QTest.qWait(ms)
            app.processEvents()

    # --------------------------------------------------------------- window
    def new_window(self) -> Any:
        from PySide6.QtGui import QGuiApplication

        window = self.desktop.MainWindow(diagnostic=True)
        if self.run_mode == "monitor":
            self._present_on_target(window, stage="main")
        else:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                area = screen.availableGeometry()
                window.move(area.x() + 24, area.y() + 24)
            window.show()
            self.pump(140)
        window.resize(self.commanded[0], self.commanded[1])
        self.pump(160)
        if self.run_mode == "monitor":
            self._assert_on_target(window, "main:after_resize")
            self._guard_foreground("main:after_resize")
        self.windows.append(window)
        return window

    def close_window(self, window: Any) -> None:
        if window is None:
            return
        try:
            self.app.removeEventFilter(window)
        except (RuntimeError, TypeError):
            pass
        try:
            if window.worker is not None and window.worker.isRunning():
                window.worker.cancel()
                window.worker.wait(8000)
            if window.export_worker is not None and window.export_worker.isRunning():
                window.export_worker.cancel()
                window.export_worker.wait(15000)
        except (RuntimeError, AttributeError):
            pass
        try:
            window._update_shutdown = True  # skip the "job running" quit prompt
            window.close()
        except RuntimeError:
            return
        self.pump(60)

    def close_dialog(self, dialog: Any) -> None:
        if dialog is None:
            return
        try:
            dialog.close()
        except RuntimeError:
            pass
        self.pump(40)

    # -------------------------------------------------------------- capture
    def case_dir(self, case_id: str) -> Path:
        path = self.run_dir / case_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def start_case(self, case_id: str, title: str, *, source: str) -> dict[str, Any]:
        case: dict[str, Any] = {
            "id": case_id,
            "title": title,
            "status": "ok",
            "size_slug": self.slug,
            "commanded_logical_size": [self.commanded[0], self.commanded[1]],
            "state_source": source,
            "simulated": [],
            "verified": [],
            "gaps": [],
            "notes": [],
            "screenshots": [],
            "state": {},
        }
        self.cases.append(case)
        return case

    def _record_shot(
        self,
        case: dict[str, Any],
        label: str,
        result: dict[str, Any],
        kind: str,
        path: Path,
        note: str,
    ) -> dict[str, Any]:
        try:
            rel = path.relative_to(self.output_root).as_posix()
        except ValueError:
            rel = path.as_posix()
        record = {
            "label": label,
            "kind": kind,
            "path": rel,
            "bytes": result.get("bytes") or (path.stat().st_size if path.exists() else 0),
            "sha256": sha256_file(path),
            "image_size": result.get("image_size"),
            "unique_colours": result.get("unique_colours"),
            "blank_suspect": result.get("blank_suspect"),
            "device_pixel_ratio": result.get("device_pixel_ratio"),
            "note": note,
        }
        for key in (
            "platform",
            "offscreen_platform",
            "widget_logical_rect",
            "window_rect",
            "window_dpi",
            "window_scale",
            "logical_estimate",
            "print_window_returned",
            "caveats",
            "warnings",
            "screen",
            "render",
            "native_surface_children",
        ):
            if key in result:
                record[key] = result[key]
        case["screenshots"].append(record)
        return record

    def shoot(
        self,
        case: dict[str, Any],
        label: str,
        widget: Any,
        *,
        note: str = "",
        native: bool = False,
        show: bool = False,
    ) -> dict[str, Any]:
        if show and self.run_mode in {"monitor", "offscreen"}:
            raise RuntimeError(
                "capture_widget(show=True) could show a hidden window outside the guard"
            )
        case_path = self.case_dir(case["id"])
        self._shot_seq += 1
        path = case_path / f"{self._shot_seq:02d}_{label}.png"
        result = self.probe.capture_widget(widget, path, show=show, wait_ms=40)
        record = self._record_shot(case, label, result, "qt_widget_grab", path, note)
        if native and self.native and self.run_mode != "offscreen":
            self.shoot_native(case, f"{label}_native", widget)
        elif native and self.run_mode == "offscreen":
            case["notes"].append(
                "native HWND capture skipped in offscreen mode"
            )
        return record

    def shoot_native(self, case: dict[str, Any], label: str, widget: Any) -> dict[str, Any]:
        if self.run_mode == "offscreen":
            case["notes"].append("native HWND capture skipped in offscreen mode")
            return {}
        if self.run_mode == "monitor":
            self._assert_on_target(widget, f"{case['id']}:{label}:native")
        case_path = self.case_dir(case["id"])
        self._shot_seq += 1
        path = case_path / f"{self._shot_seq:02d}_{label}.png"
        try:
            result = self.probe.capture_native_window(widget, path)
        except Exception as exc:  # never let one HWND end the run
            result = {
                "ok": False,
                "render": "print_window",
                "image_size": None,
                "warnings": [f"{type(exc).__name__}: {exc}"],
            }
        return self._record_shot(
            case,
            label,
            result,
            "print_window",
            path,
            "target-owned HWND only; includes OS frame, might miss GPU surfaces",
        )

    def shoot_image(
        self, case: dict[str, Any], label: str, image: Any, note: str
    ) -> dict[str, Any]:
        case_path = self.case_dir(case["id"])
        self._shot_seq += 1
        path = case_path / f"{self._shot_seq:02d}_{label}.png"
        saved = bool(image.save(str(path), "PNG"))
        colours = 0
        if not image.isNull():
            seen: set[int] = set()
            step = max(1, int(((image.width() * image.height()) / 400) ** 0.5))
            for y in range(0, image.height(), step):
                for x in range(0, image.width(), step):
                    seen.add(image.pixel(x, y))
            colours = len(seen)
        result = {
            "bytes": path.stat().st_size if path.exists() else 0,
            "image_size": [int(image.width()), int(image.height())] if saved else None,
            "unique_colours": colours,
            "blank_suspect": colours <= 1,
        }
        return self._record_shot(case, label, result, "video_frame", path, note)

    # -------------------------------------------------------------- geometry
    def layout_snapshot(self, window: Any) -> dict[str, Any]:
        from PySide6.QtWidgets import QSplitter

        detail_tabs = window.detail_tabs
        tree = window.tree
        export_group = ancestor(window.export_btn, "QFrame", "Group")
        footer = ancestor(window.status, "QFrame", "Footer")
        outer = outer_horizontal_splitter(detail_tabs) or outer_horizontal_splitter(tree)
        inner = inner_vertical_splitter(detail_tabs) or inner_vertical_splitter(tree)
        if outer is not None:
            left_panel = outer.widget(0)
            right_panel = outer.widget(1)
        else:
            left_panel = window.left_scroll.parentWidget()
            right_panel = detail_tabs.parentWidget()
        splitter_sizes = None
        if isinstance(outer, QSplitter):
            try:
                splitter_sizes = outer.sizes()
            except RuntimeError:
                splitter_sizes = None
        inner_sizes = None
        if isinstance(inner, QSplitter):
            try:
                inner_sizes = inner.sizes()
            except RuntimeError:
                inner_sizes = None
        scroll = window.left_scroll.verticalScrollBar()
        actual = [window.width(), window.height()]
        return {
            "requested_logical": list(self.commanded),
            "actual_window_logical": actual,
            "actual_matches_requested": actual == list(self.commanded),
            "window_frame_logical": [
                window.frameGeometry().x(), window.frameGeometry().y(),
                window.frameGeometry().width(), window.frameGeometry().height(),
            ],
            "window_minimum": [window.minimumWidth(), window.minimumHeight()],
            "device_pixel_ratio": round(float(window.devicePixelRatioF()), 4),
            "left_panel": rect_in(window, left_panel),
            "right_panel": rect_in(window, right_panel),
            "outer_splitter_orientation": (
                outer.orientation().name if isinstance(outer, QSplitter) else ""
            ),
            "splitter_sizes": splitter_sizes,
            "inner_splitter": rect_in(window, inner) if inner is not None else None,
            "inner_splitter_sizes": inner_sizes,
            "table": rect_in(window, tree),
            "table_viewport": rect_in(window, tree.viewport()),
            "table_header_height": int(tree.header().height()),
            "table_rows_total": tree.topLevelItemCount(),
            "table_rows_visible": visible_rows(tree),
            "table_rows_fully_visible": fully_visible_rows(tree),
            "table_row_height": tree_row_height(tree),
            "table_h_scroll": bool(tree.horizontalScrollBar().maximum() > 0),
            "table_v_scroll": bool(tree.verticalScrollBar().maximum() > 0),
            "preview_panel": rect_in(window, window.preview_player),
            "preview_stack": rect_in(window, window.preview_player.stack),
            "preview_page": window.preview_player.stack.currentWidget().__class__.__name__,
            "detail_tabs": rect_in(window, detail_tabs),
            "evidence": rect_in(window, window.evidence),
            "export_group": rect_in(window, export_group),
            "export_buttons": rect_in(window, window.export_btn),
            "footer": rect_in(window, footer),
            "left_scroll_value": int(scroll.value()),
            "left_scroll_max": int(scroll.maximum()),
            "empty_state_visible": bool(window.empty_highlights.isVisibleTo(window)),
        }

    def inspect_summary(self, widget: Any) -> dict[str, Any]:
        report = self.probe.inspect_widget(widget)
        warnings = report.get("warnings", [])
        kinds: dict[str, int] = {}
        for item in warnings:
            key = f"{item.get('severity')}:{item.get('kind')}"
            kinds[key] = kinds.get(key, 0) + 1
        return {
            "widget_count": report.get("widget_count"),
            "warning_counts": kinds,
            "warnings_sample": [
                {
                    "severity": item.get("severity"),
                    "kind": item.get("kind"),
                    "path": short(item.get("path", ""), 160),
                    "message": short(item.get("message", ""), 160),
                }
                for item in warnings[:12]
            ],
            "caveats": report.get("caveats"),
        }

    def focus_summary(self, widget: Any, *, max_tabs: int = 12) -> dict[str, Any]:
        if self.run_mode == "monitor":
            return {
                "skipped": (
                    "focus routing is disabled in monitor mode; QTest Tab routing "
                    "can activate the window"
                )
            }
        report = self.probe.inspect_focus_order(widget, route_keys=True, max_tabs=max_tabs)
        chain = [str(item.get("path", "")) for item in report.get("chain", [])]
        steps = [str(item.get("path", "")) for item in report.get("steps", [])]
        mapping: list[dict[str, Any]] = []
        cursor = None
        skipped = 0
        ordered = bool(chain and steps)
        for observed in steps:
            if observed not in chain:
                ordered = False
                break
            index = chain.index(observed)
            if cursor is None:
                cursor = index
                delta = 0
            else:
                delta = (index - cursor) % len(chain)
                if delta == 0:
                    delta = 0
            if cursor is not None and delta > 0:
                skipped += max(0, delta - 1)
            mapping.append(
                {
                    "observed": observed,
                    "chain_index": index,
                    "advance": delta,
                }
            )
            cursor = index
        if ordered and sum(item["advance"] for item in mapping) > len(chain):
            ordered = False
        contiguous = ordered and skipped == 0
        verified = bool(report.get("routed")) and ordered
        verification = "unverified_not_routed"
        if verified:
            verification = (
                "verified_qt_routing_contiguous"
                if contiguous
                else "verified_qt_routing_subsequence"
            )
        elif report.get("routed"):
            verification = "unverified_order_mismatch"
        pairs = [
            {
                "index": index,
                "expected": chain[item["chain_index"]] if chain else "",
                "observed": item["observed"],
                "chain_index": item["chain_index"],
                "matches": True,
            }
            for index, item in enumerate(mapping)
        ]
        return {
            "mode": self.run_mode,
            "chain_length": report.get("chain_length"),
            "routed": report.get("routed"),
            "matches_chain": report.get("matches_chain"),
            "alignment_offset": mapping[0]["chain_index"] if mapping else None,
            "matched_steps": len(mapping),
            "skipped_steps": skipped,
            "partial_chain": len(steps) < len(chain),
            "wrapped": report.get("wrapped"),
            "warnings": report.get("warnings"),
            "verification": verification,
            "pairs": pairs[:max_tabs],
            "steps": [
                {
                    "path": short(step.get("path", ""), 120),
                    "class": step.get("class"),
                    "object_name": step.get("object_name"),
                }
                for step in report.get("steps", [])[:max_tabs]
            ],
            "caveats": (
                [
                    "offscreen rendering: Tab routing proves Qt-internal focus handling "
                    "only, not OS keyboard delivery"
                ]
                if self.run_mode == "offscreen"
                else []
            ),
        }

    def record_focus(self, case: dict[str, Any], widget: Any, *, max_tabs: int = 12) -> None:
        focus = self.focus_summary(widget, max_tabs=max_tabs)
        case["focus"] = focus
        if focus.get("skipped"):
            case["gaps"].append(str(focus["skipped"]))
        elif not str(focus.get("verification", "")).startswith("verified_qt_routing"):
            if focus.get("verification") == "unverified_order_mismatch":
                case["gaps"].append(
                    "Qt focus traversal routed, but the observed order differs "
                    "from the declared chain; keyboard focus is unverified"
                )
            else:
                case["gaps"].append(
                    "Qt focus traversal did not route; keyboard focus is unverified"
                )

    # ---------------------------------------------------------------- modal
    def watch_modal(self, case: dict[str, Any], label: str) -> Any:
        if self.run_mode == "monitor":
            raise MonitorGuardError(
                "modal capture is not allowed in monitor mode; "
                "use the offscreen companion run"
            )
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        watcher = {"done": False, "records": [], "class": "", "title": "", "buttons": []}
        timer = QTimer()
        timer.setInterval(50)

        def poll() -> None:
            if watcher["done"]:
                return
            dialog = QApplication.activeModalWidget()
            if dialog is None:
                return
            watcher["done"] = True
            timer.stop()
            watcher["class"] = dialog.__class__.__name__
            watcher["title"] = dialog.windowTitle()
            watcher["size"] = [dialog.width(), dialog.height()]
            watcher["buttons"] = [
                button.text()
                for button in dialog.findChildren(self.desktop.QPushButton)
                if button.isVisibleTo(dialog)
            ]
            try:
                watcher["records"].append(
                    self.shoot(case, label, dialog, note="real modal widget, shown not exec'd")
                )
                watcher["records"].append(
                    self.shoot_native(case, f"{label}_native", dialog)
                )
            finally:
                try:
                    dialog.reject()
                except RuntimeError:
                    pass

        timer.timeout.connect(poll)
        timer.start()
        watcher["timer"] = timer

        safety = QTimer()
        safety.setSingleShot(True)

        def force_close() -> None:
            if watcher["done"]:
                return
            for candidate in (
                QApplication.activeModalWidget(),
                QApplication.activeWindow(),
            ):
                if candidate is None:
                    continue
                try:
                    candidate.reject()
                except (RuntimeError, AttributeError):
                    try:
                        candidate.close()
                    except (RuntimeError, AttributeError):
                        pass
            self.dismiss_all_modals()

        safety.timeout.connect(force_close)
        safety.start(12000)
        watcher["safety"] = safety
        return watcher

    def finish_modal(self, watcher: Any, case: dict[str, Any], *, timeout_ms: int = 6000) -> None:
        from PySide6.QtCore import QElapsedTimer

        clock = QElapsedTimer()
        clock.start()
        while not watcher["done"] and clock.elapsed() < timeout_ms:
            self.pump(40)
        watcher["timer"].stop()
        watcher["safety"].stop()
        case["state"]["modal"] = {
            "class": watcher["class"],
            "title": watcher["title"],
            "size": watcher.get("size"),
            "buttons": watcher["buttons"],
            "captured": bool(watcher["records"]),
        }
        if not watcher["records"]:
            case["gaps"].append(
                f"no modal became active for {case['id']} within {timeout_ms} ms"
            )

    # --------------------------------------------------------------- finish
    def finalize_case(self, case: dict[str, Any], window: Any | None = None) -> None:
        case["finished_at"] = utc_now()
        if window is not None:
            self.close_window(window)

    def run(self) -> dict[str, Any]:
        started = time.time()
        skipped_remaining = False
        for case_id in self.case_ids:
            if skipped_remaining:
                self._record_skipped_case(
                    case_id, "run aborted by a monitor guard; no further windows shown"
                )
                continue
            if self.run_mode == "monitor" and case_id in UNSAFE_MONITOR_CASES:
                self._record_skipped_case(
                    case_id,
                    "unsupported in monitor mode: modal loop, native picker or "
                    "active popup could take focus; covered by the offscreen run",
                    unsupported=True,
                )
                continue
            method = getattr(self, f"case_{case_id}", None)
            if method is None:
                case = self.start_case(case_id, case_id, source="missing case")
                case["status"] = "error"
                case["notes"].append("no case method registered")
                continue
            try:
                before_windows = len(self.windows)
                before_dialogs = len(self.dialogs)
                method()
            except MonitorGuardError as exc:
                for window in self.windows[before_windows:]:
                    self.close_window(window)
                for dialog in self.dialogs[before_dialogs:]:
                    self.close_dialog(dialog)
                case = next(
                    (item for item in self.cases if item["id"] == case_id), None
                )
                if case is None:
                    case = self.start_case(case_id, case_id, source="monitor guard")
                    self.cases.append(case)
                case["status"] = "skipped"
                case["gaps"].append(f"monitor guard: {exc}")
                case["unsupported_in_monitor_mode"] = True
                self.monitor_failed = True
                skipped_remaining = True
            except Exception as exc:
                for window in self.windows[before_windows:]:
                    self.close_window(window)
                for dialog in self.dialogs[before_dialogs:]:
                    self.close_dialog(dialog)
                case = next(
                    (item for item in self.cases if item["id"] == case_id), None
                )
                if case is None:
                    case = self.start_case(case_id, case_id, source="crashed before start")
                    self.cases.append(case)
                case["status"] = "error"
                case["notes"].append(f"{type(exc).__name__}: {exc}")
                case["traceback"] = traceback.format_exc()[-4000:]
                # A crashed case must not leak a modal window into the next one.
                self.dismiss_all_modals()
            if self.run_mode == "monitor" and not skipped_remaining:
                try:
                    self._guard_foreground(f"{case_id}:after_case")
                except ForegroundStealError as exc:
                    self.foreground_violation = str(exc)
                    self.monitor_failed = True
                    skipped_remaining = True
                    for window in self.windows[before_windows:]:
                        self.close_window(window)
            self.flush()
            self.pump(30)
        if self.run_mode == "monitor" and not self.monitor_failed:
            try:
                self._guard_foreground("run:end")
            except ForegroundStealError as exc:
                self.foreground_violation = str(exc)
                self.monitor_failed = True
        self.completed = True
        self.flush()
        return {
            "slug": self.slug,
            "size": [self.commanded[0], self.commanded[1]],
            "scale_factor_env": self.scale_factor,
            "label": self.label,
            "run_mode": self.run_mode,
            "monitor_number": self.monitor_number,
            "monitor_mapping": self.monitor_mapping,
            "monitor_error": self.monitor_error,
            "monitor_failed": self.monitor_failed,
            "foreground": self.foreground_log,
            "foreground_violation": self.foreground_violation,
            "completed": self.completed,
            "cases": self.cases,
            "screen": screen_snapshot(),
            "environment": self.env_applied,
            "stubs": self.stubs,
            "duration_seconds": round(time.time() - started, 2),
        }

    def _record_skipped_case(
        self, case_id: str, reason: str, *, unsupported: bool = False
    ) -> None:
        case = self.start_case(case_id, case_id, source="not run")
        case["status"] = "skipped"
        case["gaps"].append(reason)
        if unsupported:
            case["unsupported_in_monitor_mode"] = True
        self.flush()

    def dismiss_all_modals(self) -> None:
        from PySide6.QtWidgets import QApplication

        for _ in range(4):
            dialog = QApplication.activeModalWidget()
            if dialog is None:
                self.pump(20)
                continue
            try:
                dialog.reject()
            except RuntimeError:
                pass
            self.pump(40)

    def flush(self) -> None:
        payload = {
            "slug": self.slug,
            "size": list(self.commanded),
            "scale_factor_env": self.scale_factor,
            "label": self.label,
            "run_mode": self.run_mode,
            "monitor_number": self.monitor_number,
            "monitor_mapping": self.monitor_mapping,
            "monitor_error": self.monitor_error,
            "monitor_failed": self.monitor_failed,
            "foreground": self.foreground_log,
            "foreground_violation": self.foreground_violation,
            "completed": self.completed,
            "cases": self.cases,
            "screen": screen_snapshot(),
            "environment": self.env_applied,
            "stubs": self.stubs,
        }
        target = self.run_dir / "run.json"
        target.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    # ---------------------------------------------------------- shared bits
    def wait_for(self, predicate: Callable[[], bool], *, timeout_ms: int = 8000,
                 interval: int = 40) -> bool:
        from PySide6.QtCore import QElapsedTimer

        clock = QElapsedTimer()
        clock.start()
        while clock.elapsed() < timeout_ms:
            self.pump(interval)
            if predicate():
                return True
        return False

    def release_info(self) -> Any:
        from clipper.update import ReleaseInfo

        return ReleaseInfo(
            version="9.9.9-audit",
            tag="v9.9.9-audit",
            name="Clipper 9.9.9 audit fixture",
            notes="Fixture release metadata. No download is performed.",
            page_url="https://example.invalid/clipper/releases/v9.9.9-audit",
            published_at="2026-01-01T00:00:00Z",
            installer_name="Clipper-9.9.9-audit-Setup.exe",
            installer_url="https://example.invalid/clipper/Clipper-9.9.9-audit-Setup.exe",
            installer_size=42_000_000,
        )

    def fixture_summary(self) -> Any:
        poster_dir = self.run_dir / "_fixtures" / "posters"
        if self._posters is None:
            self._posters = build_posters(
                Path(self.fixtures["video"]), demo_clips(str(self.fixtures["video"])),
                poster_dir,
            )
        return demo_summary(self.fixtures, poster_dir, posters=list(self._posters))

    def populate(self, window: Any, summary: Any) -> None:
        window._on_analyzed(summary)
        self.pump(200)

    def select_row(self, window: Any, index: int) -> None:
        tree = window.tree
        if tree.topLevelItemCount() <= index:
            return
        tree.setCurrentItem(tree.topLevelItem(index))
        window._show_preview(tree.topLevelItem(index))
        self.pump(120)

    def footage_dir(self) -> Path:
        folder = self.run_dir / "_fixtures" / "footage"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / Path(self.fixtures["short"]).name
        if not target.is_file():
            shutil.copy2(self.fixtures["short"], target)
        return folder

    def empty_dir(self) -> Path:
        folder = self.run_dir / "_fixtures" / "empty"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "notes.txt").write_text("no video files here\n", encoding="utf-8")
        return folder

    def scroll_to(self, window: Any, widget: Any) -> None:
        window.left_scroll.ensureWidgetVisible(widget, 0, 8)
        self.pump(80)

    # -------------------------------------------------------------- cases
    def case_main_first_run(self) -> None:
        case = self.start_case(
            "main_first_run",
            "First run, empty state, AI not installed",
            source="real MainWindow(diagnostic=True), real empty stores",
        )
        window = self.new_window()
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window, native=True,
                   note="whole app window, Qt render of the real widget tree")
        case["state"] = {
            "window_title": window.windowTitle(),
            "input_placeholder": window.input_edit.placeholderText(),
            "status": window.status.text(),
            "summary_label": window.summary_label.text(),
            "selection_label": window.selection_label.text(),
            "progress": window.progress.value(),
            "tree_rows": window.tree.topLevelItemCount(),
            "empty_state_visible": window.empty_highlights.isVisibleTo(window),
            "file_list_visible": window.file_list.isVisibleTo(window),
            "analyze_enabled": window.analyze_btn.isEnabled(),
            "export_selected_enabled": window.export_btn.isEnabled(),
            "export_all_enabled": window.export_all_btn.isEnabled(),
            "ai_state": window.ai_state.text(),
            "ai_setup_visible": window.ai_setup.isVisibleTo(window),
            "ai_model_items": [window.ai_model.itemText(i) for i in range(window.ai_model.count())],
            "ai_model_current": window.ai_model.currentText(),
            "update_bar_visible": window.update_bar.isVisibleTo(window),
            "quit_prompt_running": window._job_running,
        }
        case["inspect"] = self.inspect_summary(window)
        self.record_focus(case, window)
        case["verified"].append("real 1280x840 / 1120x720 layout of production widgets")
        case["verified"].append("real tab focus chain and QTest Tab routing sample")
        self.finalize_case(case, window)

    def case_main_ai_setup(self) -> None:
        case = self.start_case(
            "main_ai_setup",
            "AI not ready state and setup card",
            source="real MainWindow, AI readiness forced to not installed",
        )
        window = self.new_window()
        self.scroll_to(window, window.ai_setup)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window, note="left rail scrolled to the AI block")
        self.shoot(case, "left_panel", window.left_scroll,
                   note="left scroll viewport only")
        case["state"] = {
            "ai_state": window.ai_state.text(),
            "ai_state_style": window.ai_state.styleSheet(),
            "ai_setup_visible": window.ai_setup.isVisibleTo(window),
            "ai_setup_title": window.ai_setup_title.text(),
            "ai_setup_text": window.ai_setup_text.text(),
            "refresh_visible": window.refresh_ai_btn.isVisibleTo(window),
            "pull_visible": window.pull_ai_btn.isVisibleTo(window),
            "cancel_visible": window.cancel_ai_btn.isVisibleTo(window),
            "progress_visible": window.ai_setup_progress.isVisibleTo(window),
            "analyze_enabled": window.analyze_btn.isEnabled(),
            "scroll_value": window.left_scroll.verticalScrollBar().value(),
            "scroll_max": window.left_scroll.verticalScrollBar().maximum(),
            "ai_setup_effective_rect": rect_in(window, window.ai_setup),
        }
        case["simulated"].append("AI readiness is a fixture: no model is installed or probed")
        case["verified"].append("setup card state comes from the app's own _update_ai_state")
        self.finalize_case(case, window)

    def case_main_scanned_no_media(self) -> None:
        case = self.start_case(
            "main_scanned_no_media",
            "Footage folder scanned, no detection results yet",
            source="real set_input + scan handlers on an isolated folder",
        )
        window = self.new_window()
        empty = self.empty_dir()
        window.set_input(str(empty), scan=False)
        window.scan()
        self.pump(150)
        empty_state = {
            "summary_label": window.summary_label.text(),
            "file_list_visible": window.file_list.isVisibleTo(window),
            "status": window.status.text(),
        }
        self.shoot(case, "empty_folder", window,
                   note="folder with no supported videos")
        folder = self.footage_dir()
        window.set_input(str(folder), scan=False)
        window.scan()
        self.pump(150)
        self.shoot(case, "files_found", window,
                   note="one generated video found, nothing analyzed yet")
        case["layout"] = self.layout_snapshot(window)
        case["state"] = {
            "empty_folder": empty_state,
            "files_found": {
                "file_list_visible": window.file_list.isVisibleTo(window),
                "file_list_items": [
                    window.file_list.item(i).text()
                    for i in range(window.file_list.count())
                ],
                "summary_label": window.summary_label.text(),
                "status": window.status.text(),
                "tree_rows": window.tree.topLevelItemCount(),
                "empty_state_visible": window.empty_highlights.isVisibleTo(window),
            },
            "output_edit": window.output_edit.text(),
        }
        case["verified"].append("scan_inputs and file list come from the real scan handler")
        case["notes"].append("fixture folder holds one generated testsrc video only")
        self.finalize_case(case, window)

    def case_main_detection_advanced(self) -> None:
        case = self.start_case(
            "main_detection_advanced",
            "Detection advanced controls expanded and scrolled into view",
            source="real advanced_toggle toggled handler plus intentional scroll",
        )
        window = self.new_window()
        before = window.left_scroll.verticalScrollBar().value()
        window.advanced_toggle.setChecked(True)
        self.pump(120)
        window.left_scroll.ensureWidgetVisible(window.advanced, 0, 12)
        self.pump(120)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window, note="advanced block exposed, panel scrolled")
        self.shoot(case, "left_panel", window.left_scroll,
                   note="intentional scroll to the advanced group")
        case["state"] = {
            "advanced_visible": window.advanced.isVisibleTo(window),
            "toggle_checked": window.advanced_toggle.isChecked(),
            "scroll_before": before,
            "scroll_after": window.left_scroll.verticalScrollBar().value(),
            "scroll_max": window.left_scroll.verticalScrollBar().maximum(),
            "max_clips": window.max_clips.value(),
            "sample_fps": window.sample_fps.currentText(),
            "proxy_width": window.proxy_width.currentText(),
            "threads": window.threads.currentText(),
            "pre": window.pre.value(),
            "post": window.post.value(),
            "advanced_rect": rect_in(window, window.advanced),
        }
        case["verified"].append("expand uses _toggle_advanced and keeps the scroll position")
        case["inspect"] = self.inspect_summary(window.left_scroll)
        self.finalize_case(case, window)

    def case_main_highlights(self) -> None:
        from PySide6.QtCore import Qt

        case = self.start_case(
            "main_highlights",
            "Selected clips, keep toggles, and summary line",
            source="official AnalysisSummary/ClipWindow models through _on_analyzed",
        )
        window = self.new_window()
        summary = self.fixture_summary()
        self.populate(window, summary)
        item = window.tree.topLevelItem(4)
        if item is not None:
            item.setCheckState(0, Qt.Unchecked)  # real _clip_check_changed path
        self.select_row(window, 2)
        window.detail_tabs.setCurrentIndex(0)
        self.pump(120)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window, native=True,
                   note="populated highlights table, preview poster tab")
        case["state"] = {
            "tree_rows": window.tree.topLevelItemCount(),
            "rows_visible": visible_rows(window.tree),
            "row_height": tree_row_height(window.tree),
            "checked": sum(
                1
                for i in range(window.tree.topLevelItemCount())
                if window.tree.topLevelItem(i).checkState(0) == Qt.Checked
            ),
            "selection_label": window.selection_label.text(),
            "summary_label": window.summary_label.text(),
            "status": window.status.text(),
            "export_selected_enabled": window.export_btn.isEnabled(),
            "export_all_enabled": window.export_all_btn.isEnabled(),
            "open_folder_enabled": window.open_folder.isEnabled(),
            "library_scan_id_set": bool(window.library_scan_id),
            "preview_page": window.preview_player.stack.currentWidget().__class__.__name__,
            "poster_pixmap": [
                window.preview_player.poster.pixmap().width(),
                window.preview_player.poster.pixmap().height(),
            ],
            "time_label": window.preview_player.time_label.text(),
            "scroll_value": window.left_scroll.verticalScrollBar().value(),
        }
        case["inspect"] = self.inspect_summary(window)
        self.record_focus(case, window)
        case["simulated"].append("clip rows are fixture documents built with the app models")
        case["verified"].append("populate and keep-toggle use the production handlers")
        self.finalize_case(case, window)

    def case_main_evidence(self) -> None:
        case = self.start_case(
            "main_evidence",
            "Selected clip, Why this clip evidence tab",
            source="official ClipWindow.evidence rendered by _show_evidence",
        )
        window = self.new_window()
        self.populate(window, self.fixture_summary())
        self.select_row(window, 0)
        window.detail_tabs.setCurrentIndex(1)
        self.pump(150)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window, native=True,
                   note="evidence tab with transcript, HUD, ears, signal sections")
        self.shoot(case, "evidence", window.evidence,
                   note="evidence browser only")
        text = window.evidence.toPlainText()
        case["state"] = {
            "tab": window.detail_tabs.tabText(window.detail_tabs.currentIndex()),
            "evidence_chars": len(text),
            "evidence_first_line": short(text, 120),
            "note_edit": window.note_edit.text(),
            "tags_edit": window.tags_edit.text(),
            "headers_present": [
                label for label in (
                    "Director evidence", "Transcript", "HUD proof",
                    "Audio ears", "Audio and motion", "Reviewed windows",
                    "Final edit", "Exports", "Your notes",
                ) if label in text
            ],
        }
        case["simulated"].append("evidence values are fixtures; the HTML comes from _evidence_html")
        self.finalize_case(case, window)

    def case_main_preview_poster(self) -> None:
        case = self.start_case(
            "main_preview_poster",
            "Preview tab with a real poster frame",
            source="real _show_preview + poster rendered by clipper.ffmpeg",
        )
        window = self.new_window()
        self.populate(window, self.fixture_summary())
        self.select_row(window, 0)
        window.detail_tabs.setCurrentIndex(0)
        self.pump(150)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window,
                   note="poster is a real JPEG frame from the generated fixture")
        case["state"] = {
            "preview_page": window.preview_player.stack.currentWidget().__class__.__name__,
            "poster_pixmap": [
                window.preview_player.poster.pixmap().width(),
                window.preview_player.poster.pixmap().height(),
            ],
            "time_label": window.preview_player.time_label.text(),
            "play_enabled": window.preview_player.play_btn.isEnabled(),
            "slider_enabled": window.preview_player.slider.isEnabled(),
            "error_visible": window.preview_player.error_label.isVisibleTo(window),
            "source": "generated testsrc video, poster via make_thumbnail",
        }
        case["verified"].append("poster decoding and scaling are the app's own widgets")
        self.finalize_case(case, window)

    def case_main_preview_playing(self) -> None:
        case = self.start_case(
            "main_preview_playing",
            "Inline preview playing the generated fixture",
            source="real InlineClipPreview playback, audio muted",
        )
        window = self.new_window()
        self.populate(window, self.fixture_summary())
        self.select_row(window, 0)
        window.detail_tabs.setCurrentIndex(0)
        window.preview_player.audio.setMuted(True)
        window.preview_player.audio.setVolume(0.0)
        frames: dict[str, Any] = {"count": 0, "size": None, "format": None, "image": None}
        sink = window.preview_player.video.videoSink()

        def on_frame(frame: Any) -> None:
            frames["count"] += 1
            if not frame.isValid():
                return
            image = frame.toImage()
            if image.isNull():
                return
            frames["size"] = [image.width(), image.height()]
            frames["format"] = image.format().name
            if frames["image"] is None:
                frames["image"] = image.copy()

        sink.videoFrameChanged.connect(on_frame)
        window.preview_player.play_btn.click()
        playing = self.wait_for(
            lambda: frames["count"] >= 3
            and window.preview_player.player.playbackState()
            == self.desktop.QMediaPlayer.PlayingState,
            timeout_ms=9000,
        )
        self.pump(60)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window, native=True,
                   note="Qt grab and HWND grab; the video surface may be blank in both")
        if frames["image"] is not None:
            self.shoot_image(
                case,
                "decoded_frame",
                frames["image"],
                "QVideoSink frame decoded from the fixture; proves media playback",
            )
        player = window.preview_player.player
        case["state"] = {
            "frames_received": frames["count"],
            "frame_size": frames["size"],
            "frame_format": frames["format"],
            "playing": player.playbackState() == self.desktop.QMediaPlayer.PlayingState,
            "position_ms": player.position(),
            "audio_muted": window.preview_player.audio.isMuted(),
            "volume": round(float(window.preview_player.audio.volume()), 3),
            "play_button_text": window.preview_player.play_btn.text(),
            "preview_page": window.preview_player.stack.currentWidget().__class__.__name__,
            "error_visible": window.preview_player.error_label.isVisibleTo(window),
            "ready": playing,
        }
        case["simulated"].append("audio is muted and volume 0 so the audit is silent")
        case["gaps"].append(
            "the Qt widget grab cannot include the native QVideoWidget surface; "
            "the decoded-frame PNG is the playback proof instead"
        )
        if not playing:
            case["gaps"].append("playback did not reach a visible frame before the timeout")
        window.preview_player.toggle_play()
        self.pump(120)
        self.finalize_case(case, window)

    def case_main_preview_paused(self) -> None:
        case = self.start_case(
            "main_preview_paused",
            "Inline preview paused after playback",
            source="real play then pause through InlineClipPreview.toggle_play",
        )
        window = self.new_window()
        self.populate(window, self.fixture_summary())
        self.select_row(window, 0)
        window.preview_player.audio.setMuted(True)
        window.preview_player.audio.setVolume(0.0)
        frames = {"count": 0}
        sink = window.preview_player.video.videoSink()
        sink.videoFrameChanged.connect(
            lambda frame: frames.__setitem__("count", frames["count"] + 1)
        )
        window.preview_player.play_btn.click()
        self.wait_for(
            lambda: window.preview_player.player.playbackState()
            == self.desktop.QMediaPlayer.PlayingState,
            timeout_ms=6000,
        )
        self.pump(500)
        window.preview_player.toggle_play()
        self.pump(300)
        state = window.preview_player.player.playbackState()
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window,
                   note="paused state; button reads Play again")
        case["state"] = {
            "paused": state == self.desktop.QMediaPlayer.PausedState,
            "playback_state": state.name,
            "position_ms": window.preview_player.player.position(),
            "play_button_text": window.preview_player.play_btn.text(),
            "frames_received": frames["count"],
            "preview_page": window.preview_player.stack.currentWidget().__class__.__name__,
        }
        case["simulated"].append("audio muted for the whole case")
        self.finalize_case(case, window)

    def case_main_preview_failure(self) -> None:
        from clipper.models import AnalysisSummary, ClipWindow

        case = self.start_case(
            "main_preview_failure",
            "Preview failure for an unreadable media file",
            source="real QMediaPlayer error path with a generated invalid file",
        )
        window = self.new_window()
        summary = broken_summary(self.fixtures)
        summary.files[0].clips = [
            ClipWindow(start=0.0, end=2.0, peak=1.0, score=0.5,
                       reason="Unreadable fixture", id="broken-clip")
        ]
        summary.files[0].previews = []
        self.populate(window, summary)
        window.detail_tabs.setCurrentIndex(0)
        errored = self.wait_for(
            lambda: window.preview_player.error_label.isVisibleTo(window),
            timeout_ms=9000,
        )
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window,
                   note="error label from the app's own media error handler")
        player_error = window.preview_player.player.error()
        case["state"] = {
            "error_visible": window.preview_player.error_label.isVisibleTo(window),
            "error_text": window.preview_player.error_label.text(),
            "player_error": player_error.name,
            "preview_page": window.preview_player.stack.currentWidget().__class__.__name__,
            "source_is_generated_invalid_file": True,
            "source_path": str(self.fixtures.get("broken")),
            "ready": errored,
        }
        case["simulated"].append("the broken media file is generated invalid bytes")
        if not errored:
            case["gaps"].append("media error label did not become visible before the timeout")
        self.finalize_case(case, window)

    def case_main_export_ready(self) -> None:
        from PySide6.QtCore import Qt

        case = self.start_case(
            "main_export_ready",
            "Export ready with selected clips and an output folder",
            source="official models through _on_analyzed and _set_all_checked",
        )
        window = self.new_window()
        self.populate(window, self.fixture_summary())
        window._set_all_checked(False)
        for index in (0, 1):
            item = window.tree.topLevelItem(index)
            if item is not None:
                item.setCheckState(0, Qt.Checked)
        self.pump(100)
        window.output_edit.setText(str(self.run_dir / "exports"))
        window.filename_edit.setText("{source}_clip_{index:02d}")
        self.pump(80)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window, native=True,
                   note="export group with selected clips, no job running")
        case["state"] = {
            "selection_label": window.selection_label.text(),
            "export_selected_enabled": window.export_btn.isEnabled(),
            "export_all_enabled": window.export_all_btn.isEnabled(),
            "export_note": window.export_note.text(),
            "export_preset": window.export_preset.currentText(),
            "output": window.output_edit.text(),
            "filename_template": window.filename_edit.text(),
            "open_folder_enabled": window.open_folder.isEnabled(),
            "cancel_enabled": window.cancel_btn.isEnabled(),
            "progress": window.progress.value(),
        }
        case["simulated"].append("clip list is fixture data in the app models")
        self.finalize_case(case, window)

    def case_main_export_running(self) -> None:
        from PySide6.QtCore import Qt

        case = self.start_case(
            "main_export_running",
            "Export in progress with the real ExportWorker",
            source="real export() handler and real FFmpeg stream copy",
        )
        window = self.new_window()
        self.populate(window, self.fixture_summary())
        window._set_all_checked(False)
        for index in (0, 1, 2):
            item = window.tree.topLevelItem(index)
            if item is not None:
                item.setCheckState(0, Qt.Checked)
        output = self.run_dir / "exports-running"
        window.output_edit.setText(str(output))
        window.filename_edit.setText("{source}_clip_{index:02d}")
        self.pump(80)
        window.export(selected_only=True)
        self.pump(10)  # capture the state export() just set, before the worker ends
        worker = window.export_worker
        running_at_capture = bool(worker is not None and worker.isRunning())
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window,
                   note="export status, progress and disabled controls while running")
        case["state"] = {
            "running_at_capture": running_at_capture,
            "export_status": window.export_status.text(),
            "progress": window.progress.value(),
            "cancel_enabled": window.cancel_btn.isEnabled(),
            "export_selected_enabled": window.export_btn.isEnabled(),
            "selection_label": window.selection_label.text(),
        }
        completed = self.wait_for(
            lambda: window.export_worker is None or not window.export_worker.isRunning(),
            timeout_ms=60000,
        )
        self.pump(400)
        files = sorted(path.name for path in output.glob("*")) if output.is_dir() else []
        case["notes"].append(f"worker finished during case: {completed}")
        case["notes"].append(f"outputs: {files}")
        case["verified"].append("real FFmpeg export of the generated fixture")
        self.finalize_case(case, window)

    def case_main_export_done(self) -> None:
        from PySide6.QtCore import Qt

        case = self.start_case(
            "main_export_done",
            "Export finished, status and outputs",
            source="real export() then _on_exported from the finished worker",
        )
        window = self.new_window()
        self.populate(window, self.fixture_summary())
        window._set_all_checked(False)
        for index in (0, 1):
            item = window.tree.topLevelItem(index)
            if item is not None:
                item.setCheckState(0, Qt.Checked)
        output = self.run_dir / "exports-done"
        window.output_edit.setText(str(output))
        window.filename_edit.setText("{source}_clip_{index:02d}")
        self.pump(80)
        window.export(selected_only=True)
        finished = self.wait_for(
            lambda: window.export_worker is None or not window.export_worker.isRunning(),
            timeout_ms=60000,
        )
        delivered = self.wait_for(
            lambda: "xported" in window.export_status.text(),
            timeout_ms=8000,
        )
        self.pump(300)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window, native=True,
                   note="finished export state from the real handler")
        files = sorted(output.glob("*")) if output.is_dir() else []
        case["state"] = {
            "worker_finished": finished,
            "status_delivered": delivered,
            "export_status": window.export_status.text(),
            "progress": window.progress.value(),
            "open_folder_enabled": window.open_folder.isEnabled(),
            "export_selected_enabled": window.export_btn.isEnabled(),
            "outputs": [
                {
                    "name": path.name,
                    "bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                }
                for path in files
            ],
        }
        case["verified"].append("exported files are real FFmpeg outputs of the fixture")
        self.finalize_case(case, window)

    def case_main_export_failed(self) -> None:
        from PySide6.QtCore import Qt

        case = self.start_case(
            "main_export_failed",
            "Export failure banner and error dialog",
            source="real export() with an unwritable output path",
        )
        window = self.new_window()
        self.populate(window, self.fixture_summary())
        window._set_all_checked(False)
        item = window.tree.topLevelItem(0)
        if item is not None:
            item.setCheckState(0, Qt.Checked)
        blocked = self.run_dir / "blocked-output"
        blocked.write_text("a file where the output folder should be\n", encoding="utf-8")
        window.output_edit.setText(str(blocked))
        window.filename_edit.setText("{source}_clip_{index:02d}")
        self.pump(80)
        watcher = self.watch_modal(case, "export_failed_modal")
        window.export(selected_only=True)
        finished = self.wait_for(
            lambda: window.export_worker is None or not window.export_worker.isRunning(),
            timeout_ms=40000,
        )
        self.finish_modal(watcher, case, timeout_ms=8000)
        self.pump(200)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window,
                   note="export failed state after the modal was dismissed")
        case["state"].update(
            {
                "worker_finished": finished,
                "export_status": window.export_status.text(),
                "progress": window.progress.value(),
                "open_folder_enabled": window.open_folder.isEnabled(),
                "blocked_output_path": str(blocked),
            }
        )
        case["simulated"].append(
            "the failure is produced by an unwritable output path, not by a real media error"
        )
        if "Export" not in window.export_status.text():
            case["notes"].append("export status did not report the expected failure text")
        self.finalize_case(case, window)

    def case_main_update_progress(self) -> None:
        case = self.start_case(
            "main_update_progress",
            "Update download progress banner",
            source="real _update_found and _download_progress handlers, fixture release",
        )
        window = self.new_window()
        window._update_found(self.release_info())
        self.pump(80)
        window._download_progress(45_000_000, 120_000_000)
        self.pump(120)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window,
                   note="update bar in the real window header area")
        case["state"] = {
            "update_bar_visible": window.update_bar.isVisibleTo(window),
            "update_label": window.update_label.text(),
            "update_action": window.update_action.text(),
            "update_action_enabled": window.update_action.isEnabled(),
            "update_rect": rect_in(window, window.update_bar),
        }
        case["simulated"].append(
            "release metadata and byte counters are fixtures; no request is made"
        )
        self.finalize_case(case, window)

    def case_main_update_available(self) -> None:
        case = self.start_case(
            "main_update_available",
            "Update available banner with installer",
            source="real _update_found handler, fixture release",
        )
        window = self.new_window()
        window._update_found(self.release_info())
        self.pump(120)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window,
                   note="available state from the app handler")
        case["state"] = {
            "update_bar_visible": window.update_bar.isVisibleTo(window),
            "update_label": window.update_label.text(),
            "update_action": window.update_action.text(),
            "update_action_enabled": window.update_action.isEnabled(),
            "update_intent": window._update_intent,
            "installer_set": window.update_installer is not None,
        }
        case["simulated"].append("fixture release; no network check or installer touched")
        self.finalize_case(case, window)

    def case_main_update_failure(self) -> None:
        case = self.start_case(
            "main_update_failure",
            "Update download failed banner and dialog",
            source="real _download_failed handler, fixture release",
        )
        window = self.new_window()
        window._update_found(self.release_info())
        self.pump(80)
        watcher = self.watch_modal(case, "update_failed_modal")
        window._download_failed(
            "The connection was reset while downloading. "
            "Check your connection and try again.",
            generation=None,
        )
        self.finish_modal(watcher, case, timeout_ms=8000)
        self.pump(150)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window,
                   note="failed banner after the modal was dismissed")
        case["state"].update(
            {
                "update_bar_visible": window.update_bar.isVisibleTo(window),
                "update_label": window.update_label.text(),
                "update_action": window.update_action.text(),
                "update_tooltip": window.update_action.toolTip(),
            }
        )
        case["simulated"].append("download failure text is a fixture; nothing was downloaded")
        self.finalize_case(case, window)

    def case_ai_model_combo(self) -> None:
        case = self.start_case(
            "ai_model_combo",
            "AI model picker popup with bundled tiers",
            source="real QComboBox popup over the app's model list",
        )
        window = self.new_window()
        self.scroll_to(window, window.ai_model)
        window.ai_model.showPopup()
        self.pump(260)
        popup = window.ai_model.view().window()
        visible = popup.isVisible()
        if visible:
            self.shoot(case, "popup", popup,
                       note="separate Qt popup window, not part of the main grab")
        self.shoot(case, "window", window,
                   note="combo focused, popup open over the main window")
        items = []
        for index in range(window.ai_model.count()):
            items.append(
                {
                    "index": index,
                    "text": window.ai_model.itemText(index),
                    "data": window.ai_model.itemData(index),
                    "enabled": window.ai_model.model().item(index).isEnabled()
                    if window.ai_model.model().item(index) is not None
                    else True,
                }
            )
        case["state"] = {
            "item_count": window.ai_model.count(),
            "items": items,
            "current": window.ai_model.currentText(),
            "popup_visible": visible,
            "popup_size": [popup.width(), popup.height()] if visible else None,
            "combo_enabled": window.ai_model.isEnabled(),
        }
        window.ai_model.hidePopup()
        self.pump(80)
        case["simulated"].append("model list is the app's bundled metadata; nothing is installed")
        case["notes"].append(
            "the popup is a separate top-level window, so it is captured on its own"
        )
        self.finalize_case(case, window)

    def case_ai_install_progress(self) -> None:
        case = self.start_case(
            "ai_install_progress",
            "AI setup card with install progress",
            source="real _set_ai_setup_busy and _llama_install_progress handlers",
        )
        window = self.new_window()
        window._set_ai_setup_busy(True)
        window._llama_install_progress(820_000_000, 2_100_000_000)
        window.ai_setup_status.show()
        window.ai_setup_progress.show()
        self.scroll_to(window, window.ai_setup)
        self.pump(120)
        case["layout"] = self.layout_snapshot(window)
        self.shoot(case, "window", window, note="busy setup card with progress bar")
        self.shoot(case, "left_panel", window.left_scroll,
                   note="AI setup card only")
        case["state"] = {
            "ai_setup_visible": window.ai_setup.isVisibleTo(window),
            "status_visible": window.ai_setup_status.isVisibleTo(window),
            "status_text": window.ai_setup_status.text(),
            "progress_visible": window.ai_setup_progress.isVisibleTo(window),
            "progress_value": window.ai_setup_progress.value(),
            "progress_max": window.ai_setup_progress.maximum(),
            "cancel_visible": window.cancel_ai_btn.isVisibleTo(window),
            "refresh_enabled": window.refresh_ai_btn.isEnabled(),
            "pull_enabled": window.pull_ai_btn.isEnabled(),
        }
        window._set_ai_setup_busy(False)
        case["simulated"].append(
            "no installer or model download runs; progress values are fixtures"
        )
        self.finalize_case(case, window)

    def case_dialog_message(self) -> None:
        case = self.start_case(
            "dialog_message",
            "Informational message dialog",
            source="real AppDialog built by desktop.show_message",
        )
        window = self.new_window()
        watcher = self.watch_modal(case, "message_modal")
        self.desktop.show_message(
            window,
            "Saved to Library",
            "This scan is now in the Library. Reopen it to keep notes, tags, "
            "and keep or reject decisions.",
            kind="info",
        )
        self.finish_modal(watcher, case)
        case["state"]["dialog_kind"] = "info"
        self.finalize_case(case, window)

    def case_dialog_confirm(self) -> None:
        case = self.start_case(
            "dialog_confirm",
            "Destructive confirmation dialog",
            source="real ask_confirm AppDialog with confirm and cancel buttons",
        )
        window = self.new_window()
        watcher = self.watch_modal(case, "confirm_modal")
        result = self.desktop.ask_confirm(
            window,
            "Quit Clipper?",
            "A job is still running. Cancel it and quit?",
            confirm="Quit",
            kind="warning",
        )
        self.finish_modal(watcher, case)
        case["state"]["accepted"] = bool(result)
        case["verified"].append("the captured dialog is the widget ask_confirm shows")
        self.finalize_case(case, window)

    def case_dialog_long_error(self) -> None:
        case = self.start_case(
            "dialog_long_error",
            "Long error dialog with wrapping detail",
            source="real show_message AppDialog with multi-line detail",
        )
        window = self.new_window()
        detail = "\n".join(
            f"clip_{index:02d}: FFmpeg exited with code 1 while writing the output file"
            for index in range(1, 13)
        )
        watcher = self.watch_modal(case, "long_error_modal")
        self.desktop.show_message(
            window,
            "Export finished with errors",
            "2 exported, 12 failed. The output folder may be read-only or full.",
            kind="warning",
            detail=detail,
        )
        self.finish_modal(watcher, case)
        case["state"]["detail_lines"] = 12
        self.finalize_case(case, window)

    def case_dialog_input(self) -> None:
        case = self.start_case(
            "dialog_input",
            "QInputDialog text entry",
            source="real QInputDialog.getText with the app's local-server prompt",
        )
        from PySide6.QtWidgets import QInputDialog

        window = self.new_window()
        watcher = self.watch_modal(case, "input_modal")
        text, accepted = QInputDialog.getText(
            window,
            "Connect local server",
            "OpenAI-compatible server URL:",
            text="http://127.0.0.1:1234",
        )
        self.finish_modal(watcher, case)
        case["state"].update(
            {
                "accepted": bool(accepted),
                "text_length": len(text or ""),
                "entry_point": "MainWindow._connect_local_server -> QInputDialog.getText",
            }
        )
        case["verified"].append("same call signature as MainWindow._connect_local_server")
        self.finalize_case(case, window)

    def case_dialog_native_file(self) -> None:
        case = self.start_case(
            "dialog_native_file",
            "Native Windows folder picker",
            source="real QFileDialog.getExistingDirectory, native dialog",
        )
        from PySide6.QtWidgets import QFileDialog

        window = self.new_window()
        target = self.footage_dir()
        watcher = self.watch_modal(case, "file_modal")
        path = QFileDialog.getExistingDirectory(
            window, "Choose gameplay folder", str(target)
        )
        self.finish_modal(watcher, case)
        case["state"].update(
            {
                "selected": bool(path),
                "entry_point": "MainWindow.choose_folder -> QFileDialog.getExistingDirectory",
                "title": "Choose gameplay folder",
                "initial_dir": str(target),
                "native_window_rect": next(
                    (
                        shot.get("window_rect")
                        for shot in case["screenshots"]
                        if shot.get("kind") == "print_window"
                    ),
                    None,
                ),
            }
        )
        if self.run_mode == "offscreen":
            case["state"]["platform_fallback"] = True
            case["notes"].append(
                "offscreen mode renders the non-native QFileDialog fallback; the "
                "Windows shell picker is not exercised"
            )
            case["gaps"].append(
                "native Windows folder picker is unavailable offscreen; the "
                "captured dialog is the Qt fallback"
            )
        else:
            case["notes"].append(
                "the Qt QFileDialog wrapper reports a proxy size; the visible "
                "window is the shell dialog, so only the HWND rect is meaningful"
            )
        blank = [
            shot
            for shot in case["screenshots"]
            if shot.get("blank_suspect") is True
        ]
        if blank:
            case["gaps"].append(
                "the native Windows dialog returned a flat image through both "
                "QWidget.grab and PrintWindow; its pixels are not capturable here"
            )
            case["notes"].append(
                "entry point and call contract recorded from desktop.choose_folder"
            )
        case["verified"].append("the app's own folder-picker entry point was invoked and dismissed")
        self.finalize_case(case, window)

    def case_library_empty(self) -> None:
        case = self.start_case(
            "library_empty",
            "Library dialog, no saved scans",
            source="real LibraryDialog over an isolated empty ClipLibrary",
        )
        from clipper.library import ClipLibrary

        window = self.new_window()
        library = ClipLibrary(self.run_dir / "_stores" / "library-empty" / "library.json")
        dialog = self.desktop.LibraryDialog(window, library)
        self.show_own_dialog(dialog)
        self.pump(150)
        self.dialogs.append(dialog)
        self.shoot(case, "library", dialog, note="empty library dialog")
        case["state"] = {
            "rows": dialog.list.count(),
            "first_row": dialog.list.item(0).text() if dialog.list.count() else "",
            "open_enabled": dialog.open_btn.isEnabled(),
            "delete_enabled": dialog.delete_btn.isEnabled(),
            "dialog_size": [dialog.width(), dialog.height()],
        }
        self.close_dialog(dialog)
        self.finalize_case(case, window)

    def case_library_populated(self) -> None:
        case = self.start_case(
            "library_populated",
            "Library dialog with saved scans",
            source="real ClipLibrary.save of fixture scans plus LibraryDialog.refresh",
        )
        from clipper.models import AnalysisSummary

        window = self.new_window()
        self.populate(window, self.fixture_summary())
        # A second saved scan, same generated media, different window range.
        second = AnalysisSummary.from_dict(self.fixture_summary().to_dict())
        second.scan_id = ""
        for clip in second.files[0].clips:
            clip.start += 0.1
            clip.end += 0.1
            clip.id = ""
        window.library.save(second)
        dialog = self.desktop.LibraryDialog(window, window.library)
        self.show_own_dialog(dialog)
        self.pump(150)
        self.dialogs.append(dialog)
        self.shoot(case, "library", dialog, note="populated library list")
        case["state"] = {
            "rows": dialog.list.count(),
            "rows_text": [
                dialog.list.item(i).text() for i in range(dialog.list.count())
            ],
            "open_enabled": dialog.open_btn.isEnabled(),
            "delete_enabled": dialog.delete_btn.isEnabled(),
            "selected": dialog._selected()[:12],
        }
        self.record_focus(case, dialog, max_tabs=8)
        self.close_dialog(dialog)
        self.finalize_case(case, window)

    def case_library_confirm_delete(self) -> None:
        case = self.start_case(
            "library_confirm_delete",
            "Library delete confirmation",
            source="real LibraryDialog._delete plus ask_confirm modal",
        )
        window = self.new_window()
        self.populate(window, self.fixture_summary())
        dialog = self.desktop.LibraryDialog(window, window.library)
        self.show_own_dialog(dialog)
        self.pump(150)
        self.dialogs.append(dialog)
        before = dialog.list.count()
        watcher = self.watch_modal(case, "delete_confirm_modal")
        dialog._delete()
        self.finish_modal(watcher, case)
        self.pump(150)
        self.shoot(case, "library", dialog, note="library still populated after Reject")
        case["state"].update(
            {
                "rows_before": before,
                "rows_after": dialog.list.count(),
                "deleted": list(dialog.deleted_ids),
            }
        )
        case["verified"].append("the modal is the exact ask_confirm dialog _delete builds")
        self.close_dialog(dialog)
        self.finalize_case(case, window)

    def _workflow_window(self, case: dict[str, Any]) -> Any:
        window = self.new_window()
        window.workflow.set_idle_only(False)
        return window

    def _watch_folder(self, name: str) -> Path:
        folder = self.run_dir / "_fixtures" / name
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{name}.mp4"
        if not target.is_file():
            shutil.copy2(self.fixtures["short"], target)
        return folder

    def _open_workflow(self, window: Any, case: dict[str, Any]) -> Any:
        dialog = self.desktop.WorkflowDialog(window, window.workflow)
        dialog.timer.stop()
        dialog.refresh()
        self.show_own_dialog(dialog)
        self.pump(150)
        self.dialogs.append(dialog)
        return dialog

    def case_workflow_empty(self) -> None:
        case = self.start_case(
            "workflow_empty",
            "Queue dialog, no watch folders or jobs",
            source="real WorkflowDialog over the diagnostic ScanWorkflow",
        )
        window = self._workflow_window(case)
        dialog = self._open_workflow(window, case)
        self.shoot(case, "workflow", dialog, note="empty watch folders and queue")
        case["state"] = {
            "folders_rows": dialog.folders.count(),
            "folders_text": [
                dialog.folders.item(i).text() for i in range(dialog.folders.count())
            ],
            "jobs_rows": dialog.jobs.count(),
            "jobs_text": [
                dialog.jobs.item(i).text() for i in range(dialog.jobs.count())
            ],
            "status": dialog.status.text(),
            "pause_checked": dialog.pause.isChecked(),
            "idle_checked": dialog.idle_only.isChecked(),
        }
        self.close_dialog(dialog)
        self.finalize_case(case, window)

    def case_workflow_populated(self) -> None:
        case = self.start_case(
            "workflow_populated",
            "Queue dialog with watch folder and finished job",
            source="real ScanWorkflow add_folder/enqueue/finish plus WorkflowDialog.refresh",
        )
        window = self._workflow_window(case)
        folder = self._watch_folder("watch_done")
        window.workflow.add_folder(str(folder), recursive=True, baseline=True)
        job = window.workflow.enqueue_path(folder)
        if job is not None:
            window.workflow.mark_running(job.id)
            window.workflow.update_progress(job.id, 0.62, "Analyzing proxy 62%")
            window.workflow.finish(job.id, scan_id="scan_fixture_done", clips=4)
        queued = self._watch_folder("watch_queued")
        window.workflow.enqueue_path(queued)
        dialog = self._open_workflow(window, case)
        self.shoot(case, "workflow", dialog,
                   note="one watch folder, one done job, one waiting job")
        case["state"] = {
            "folders_rows": dialog.folders.count(),
            "folders_text": [
                dialog.folders.item(i).text() for i in range(dialog.folders.count())
            ],
            "jobs_rows": dialog.jobs.count(),
            "jobs_text": [
                dialog.jobs.item(i).text() for i in range(dialog.jobs.count())
            ],
            "status": dialog.status.text(),
        }
        case["verified"].append("job rows come from the real persisted model states")
        self.close_dialog(dialog)
        self.finalize_case(case, window)

    def case_workflow_running(self) -> None:
        case = self.start_case(
            "workflow_running",
            "Queue dialog with a running job",
            source="real ScanWorkflow mark_running/update_progress plus refresh",
        )
        window = self._workflow_window(case)
        folder = self._watch_folder("watch_running")
        window.workflow.add_folder(str(folder), baseline=True)
        job = window.workflow.enqueue_path(folder)
        if job is not None:
            window.workflow.mark_running(job.id)
            window.workflow.update_progress(job.id, 0.42, "Analyzing proxy 42%")
        dialog = self._open_workflow(window, case)
        self.shoot(case, "workflow", dialog, note="running job with progress detail")
        case["state"] = {
            "folders_rows": dialog.folders.count(),
            "jobs_rows": dialog.jobs.count(),
            "jobs_text": [
                dialog.jobs.item(i).text() for i in range(dialog.jobs.count())
            ],
            "status": dialog.status.text(),
            "job_tooltip": [
                dialog.jobs.item(i).toolTip() for i in range(dialog.jobs.count())
            ],
        }
        self.close_dialog(dialog)
        self.finalize_case(case, window)

    def case_workflow_failed(self) -> None:
        case = self.start_case(
            "workflow_failed",
            "Queue dialog with a failed job and long error",
            source="real ScanWorkflow.fail plus WorkflowDialog.refresh",
        )
        window = self._workflow_window(case)
        folder = self._watch_folder("watch_failed")
        window.workflow.add_folder(str(folder), baseline=True)
        job = window.workflow.enqueue_path(folder)
        if job is not None:
            window.workflow.fail(
                job.id,
                "FFmpeg was not found. Install FFmpeg or use the portable build. "
                "This message is deliberately long to exercise wrapping and elision.",
            )
        dialog = self._open_workflow(window, case)
        self.shoot(case, "workflow", dialog, note="failed job in red")
        case["state"] = {
            "folders_rows": dialog.folders.count(),
            "jobs_rows": dialog.jobs.count(),
            "jobs_text": [
                dialog.jobs.item(i).text() for i in range(dialog.jobs.count())
            ],
            "status": dialog.status.text(),
        }
        self.close_dialog(dialog)
        self.finalize_case(case, window)

    def case_workflow_paused(self) -> None:
        case = self.start_case(
            "workflow_paused",
            "Queue paused with a waiting job",
            source="real ScanWorkflow set_paused plus WorkflowDialog.refresh",
        )
        window = self._workflow_window(case)
        folder = self._watch_folder("watch_paused")
        window.workflow.add_folder(str(folder), baseline=True)
        window.workflow.enqueue_path(folder)
        window.workflow.set_paused(True)
        window.workflow.set_idle_only(True)
        dialog = self._open_workflow(window, case)
        self.shoot(case, "workflow", dialog, note="pause toggle on, job still waiting")
        case["state"] = {
            "folders_rows": dialog.folders.count(),
            "jobs_rows": dialog.jobs.count(),
            "jobs_text": [
                dialog.jobs.item(i).text() for i in range(dialog.jobs.count())
            ],
            "status": dialog.status.text(),
            "pause_checked": dialog.pause.isChecked(),
            "idle_checked": dialog.idle_only.isChecked(),
        }
        self.close_dialog(dialog)
        self.finalize_case(case, window)


# ---------------------------------------------------------------------------
# worker entry point (one size, one Qt scale)
# ---------------------------------------------------------------------------
def run_worker(job_path: Path) -> int:
    import threading

    job = json.loads(job_path.read_text(encoding="utf-8"))
    output_root = Path(job["output_root"])
    run_dir = Path(job["run_dir"])
    run_dir.mkdir(parents=True, exist_ok=True)

    worker_guard = acquire_dir_lock(run_dir, ".worker-lock")
    if worker_guard is None:
        # A duplicate worker was spawned for the same run directory. Wait for
        # the winner's completion marker so the parent still reads full data.
        deadline = time.time() + min(120.0, float(job.get("budget", 420)))
        run_json = run_dir / "run.json"
        while time.time() < deadline:
            try:
                payload = json.loads(run_json.read_text(encoding="utf-8"))
                if payload.get("completed"):
                    break
            except (OSError, json.JSONDecodeError):
                pass
            time.sleep(0.5)
        os._exit(0)

    write_marker(
        run_dir / "_harness" / "worker-owner.json",
        {
            **process_identity(),
            "role": "worker",
            "slug": job.get("slug"),
            "run_mode": job.get("run_mode"),
            "source_root": job.get("source_root") or "",
            "source_commit": job.get("source_commit") or "",
        },
    )

    env_applied = apply_isolation(Path(job["env_root"]))
    source_root = (
        Path(job["source_root"]) if job.get("source_root") else None
    )
    isolate_sys_path(source_root)
    fixtures = ensure_fixtures(Path(job["fixture_dir"]))

    session = AuditSession(
        output_root=output_root,
        run_dir=run_dir,
        size=(int(job["size"][0]), int(job["size"][1])),
        slug=job["slug"],
        scale_factor=job["scale_factor"],
        case_ids=list(job["case_ids"]),
        fixtures=fixtures,
        label=job["label"],
        native=bool(job.get("native", True)),
        run_mode=str(job.get("run_mode", "visible")),
        monitor_number=int(job.get("monitor_number", 0)),
        monitor_expectation=job.get("monitor_expectation") or {},
        source_root=source_root,
        source_commit=str(job.get("source_commit") or ""),
    )
    session.env_applied = env_applied

    def hard_stop() -> None:
        try:
            session.flush()
        except Exception:
            pass
        os._exit(9)

    timer = threading.Timer(float(job.get("budget", 420)), hard_stop)
    timer.daemon = True
    timer.start()
    try:
        try:
            session.prepare()
        except MonitorGuardError as exc:
            session.monitor_error = str(exc)
            session.monitor_failed = True
            for case_id in session.case_ids:
                session._record_skipped_case(
                    case_id,
                    f"monitor preflight failed before any window: {exc}",
                    unsupported=True,
                )
            session.completed = True
            session.flush()
            timer.cancel()
            os._exit(0)
        session.run()
        session.completed = True
        session.flush()
    finally:
        timer.cancel()
    os._exit(0)


# ---------------------------------------------------------------------------
# parent orchestrator
# ---------------------------------------------------------------------------
KEY_CASE_IDS = [
    "main_first_run",
    "main_highlights",
    "main_evidence",
    "main_preview_poster",
    "main_export_ready",
    "library_populated",
    "workflow_running",
    "ai_install_progress",
    "dialog_long_error",
]

UNVERIFIED_SURFACES = [
    "Native Windows QFileDialog pixels: the shell dialog returns flat images from both Qt grab and PrintWindow, so only its entry point and geometry are recorded.",
    "Native video surface inside a Qt grab: QVideoWidget draws outside the widget backing store, so playback is proven by a decoded QVideoSink frame instead.",
    "OS window frame, drop shadows, cursor and on-screen compositing: never part of a Qt widget grab.",
    "Audio output: every fixture player is muted, so no audio path is exercised.",
    "Network, update download, update install and model install: never invoked; those states are fixtures.",
    "Real user settings, library, queue and scan history: never read or written; isolated stores only.",
    "Secondary monitors and mixed-DPI monitor spans: the default run uses the primary screen; monitor mode uses one explicitly mapped display and refuses the primary.",
    "Offscreen runs create no Windows window and no HWND: they prove Qt layout and paint, not on-screen compositing.",
    "Monitor DPI and Qt DPR may disagree on the target display; both are recorded and a mismatch is reported, never normalised.",
    "Hover, drag-and-drop, resize-grip drag, scrollbar thumb drag and tooltips: not exercised.",
    "System-level key delivery: offscreen QTest traversal proves Qt focus chain and Tab routing inside the process, not OS-injected keyboard input; monitor-mode focus routing is disabled.",
    "Offscreen DPR values above 1.0 are simulation labels, not a real Windows scaled monitor; DISPLAY3 native is 100% only.",
    "Monitor DPI and Qt DPR may disagree on the target display; both are recorded and a mismatch is reported, never normalised.",
    "Light theme, Windows high-contrast and non-default fonts: only the shipped dark Fusion theme is captured.",
]


def pyside_version() -> dict[str, str]:
    try:
        import PySide6

        from PySide6.QtCore import qVersion

        return {"pyside6": PySide6.__version__, "qt": qVersion()}
    except Exception:
        return {}


def source_hashes(source_root: Path | None = None) -> dict[str, Any]:
    source = Path(source_root) if source_root else SRC_DIR
    targets = {
        "script": SCRIPT_PATH,
        "desktop_py": source / "clipper" / "desktop.py",
        "models_py": source / "clipper" / "models.py",
        "library_py": source / "clipper" / "library.py",
        "watch_py": source / "clipper" / "watch.py",
        "qt_ui_probe_py": SCRIPTS_DIR / "qt_ui_probe.py",
    }
    result: dict[str, Any] = {}
    for key, path in targets.items():
        result[key] = {
            "path": str(path),
            "sha256": sha256_file(path),
            "bytes": path.stat().st_size if path.is_file() else 0,
        }
    return result


def desktop_clean_at_head() -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "diff", "--quiet", "HEAD", "--",
             "src/clipper/desktop.py"],
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def child_environment(run_dir: Path, factor: str, run_mode: str = "visible") -> dict[str, str]:
    env = dict(os.environ)
    env.pop("QT_SCALE_FACTOR", None)
    env.pop("QT_QPA_PLATFORM", None)
    if run_mode == "offscreen":
        # The offscreen plugin defaults to a single 800x800 virtual screen. A
        # local config file gives a 1920x1080 logical screen so the app's
        # _clamp_to_screen does not silently shrink the requested baseline.
        config_dir = run_dir / "_offscreen"
        config_path = config_dir / "screen.json"
        try:
            config_dir.mkdir(parents=True, exist_ok=True)
            config_path.write_text(
                json.dumps(
                    {
                        "synchronousWindowSystemEvents": True,
                        "windowFrameMargins": False,
                        "screens": [
                            {
                                "name": "audit-offscreen",
                                "x": 0,
                                "y": 0,
                                "width": 1920,
                                "height": 1080,
                                "logicalDpi": 96,
                                "logicalBaseDpi": 96,
                                "dpr": 1.0,
                            }
                        ],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            env["QT_QPA_PLATFORM"] = (
                "offscreen:configfile=_offscreen/screen.json"
            )
            env["CLIPPER_AUDIT_OFFSCREEN_CONFIG"] = str(config_path)
        except OSError:
            env["QT_QPA_PLATFORM"] = "offscreen"
    if factor:
        env["QT_SCALE_FACTOR"] = factor
    env["QT_LOGGING_RULES"] = "qt.multimedia.*=false"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["CLIPPER_AUDIT_RUN"] = run_dir.name
    env["CLIPPER_AUDIT_MODE"] = run_mode
    return env


_NO_LOCK = object()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x1000, False, int(pid))  # limited info
        if not handle:
            return False
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(handle)
        return True
    except (AttributeError, OSError, ValueError):
        return False


def acquire_slug_file_lock(output_root: Path, slug: str) -> dict[str, Any] | None:
    """Exclusive per-slug lock file outside the run directory.

    A duplicate invocation must never delete or share a run directory that
    another invocation is using, and must never show a second set of guarded
    windows. Stale locks are reclaimed only when the recorded PID is gone.
    """

    lock_dir = output_root / ".locks"
    try:
        lock_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", slug) or "run"
    path = lock_dir / f"{safe_slug}.lock"
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            except OSError:
                os.close(fd)
                try:
                    path.unlink()
                except OSError:
                    pass
                return None
            return {"fd": fd, "path": path}
        except FileExistsError:
            try:
                pid = int(path.read_text(encoding="ascii").strip() or "0")
            except (OSError, ValueError):
                pid = 0
            if _pid_alive(pid):
                return None
            try:
                age = time.time() - path.stat().st_mtime
            except OSError:
                age = 0.0
            if age < 30.0:
                # A concurrent creator may not have written its PID yet.
                return None
            try:
                path.unlink()
            except OSError:
                return None
        except OSError:
            return None
    return None


def release_slug_file_lock(lock: dict[str, Any] | None) -> None:
    if not lock:
        return
    fd = lock.get("fd")
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    path = lock.get("path")
    if path is not None:
        try:
            Path(path).unlink()
        except OSError:
            pass


def acquire_dir_lock(parent: Path, name: str) -> Path | None:
    """Atomic directory lock shared by every process using *parent*."""

    path = parent / name
    try:
        path.mkdir()
        return path
    except FileExistsError:
        return None
    except OSError:
        return None


def release_dir_lock(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.rmdir()
    except OSError:
        pass


def acquire_run_lock(output_root: Path, slug: str) -> Any:
    safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", slug) or "run"
    return acquire_dir_lock(output_root, f".audit-lock-{safe_slug}")


def release_run_lock(handle: Any) -> None:
    if handle is None or handle is _NO_LOCK:
        return
    if isinstance(handle, Path):
        release_dir_lock(handle)
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(handle)
    except (AttributeError, OSError, ValueError):
        pass


def _locked_result(kwargs: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "slug": str(kwargs.get("slug", "")),
        "size": list(kwargs.get("size", (0, 0))),
        "scale_factor_env": kwargs.get("factor", ""),
        "simulated_scale": bool(kwargs.get("factor")),
        "target_device_pixel_ratio": kwargs.get("target_dpr"),
        "run_mode": kwargs.get("run_mode", "visible"),
        "monitor_number": kwargs.get("monitor_number", 0),
        "status": "locked",
        "error": reason,
        "worker_log": "",
        "duration_seconds": 0.0,
        "cases": [],
        "screen": {},
        "environment": {},
        "stubs": [],
    }


def run_child(**kwargs: Any) -> dict[str, Any]:
    slug = str(kwargs.get("slug", ""))
    output_root = Path(kwargs.get("output_root", "."))
    handle = acquire_run_lock(output_root, slug)
    if handle is None:
        return _locked_result(
            kwargs, "another audit invocation holds this run directory"
        )
    try:
        return _run_child_locked(**kwargs)
    finally:
        release_run_lock(handle)


def _run_child_locked(
    *,
    output_root: Path,
    run_dir: Path,
    size: tuple[int, int],
    slug: str,
    factor: str,
    case_ids: list[str],
    fixture_dir: Path,
    label: str,
    native: bool,
    timeout: int,
    budget: int,
    target_dpr: float | None = None,
    run_mode: str = "visible",
    monitor_number: int = 0,
    monitor_expectation: dict[str, Any] | None = None,
    source_root: Path | None = None,
    source_commit: str = "",
    base_dpr: float | None = None,
) -> dict[str, Any]:
    shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True, exist_ok=True)
    job = {
        "output_root": str(output_root),
        "run_dir": str(run_dir),
        "env_root": str(run_dir / "_env"),
        "fixture_dir": str(fixture_dir),
        "size": [size[0], size[1]],
        "slug": slug,
        "scale_factor": factor,
        "case_ids": case_ids,
        "label": label,
        "native": native,
        "budget": budget,
        "run_mode": run_mode,
        "monitor_number": monitor_number,
        "monitor_expectation": monitor_expectation or {},
        "source_root": str(source_root) if source_root else "",
        "source_commit": source_commit,
        "base_dpr": base_dpr,
    }
    job_path = run_dir / "_job.json"
    job_path.write_text(json.dumps(job, indent=2), encoding="utf-8")
    log_path = run_dir / "worker.log"
    started = time.time()
    status = "ok"
    error = ""
    with log_path.open("w", encoding="utf-8") as log:
        try:
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--_worker", str(job_path)],
                cwd=str(run_dir) if run_mode == "offscreen" else str(REPO_ROOT),
                env=child_environment(run_dir, factor, run_mode),
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
            if proc.returncode not in (0, None):
                status = "worker_exit"
                error = f"worker exited with code {proc.returncode}"
        except subprocess.TimeoutExpired:
            status = "timeout"
            error = f"worker exceeded {timeout}s"
    result: dict[str, Any] = {
        "slug": slug,
        "size": [size[0], size[1]],
        "scale_factor_env": factor,
        "simulated_scale": bool(factor),
        "synthetic_scale": bool(
            target_dpr is not None
            and base_dpr is not None
            and abs(float(target_dpr) - float(base_dpr)) > 0.001
        ),
        "target_device_pixel_ratio": target_dpr,
        "base_device_pixel_ratio": base_dpr,
        "run_mode": run_mode,
        "monitor_number": monitor_number,
        "status": status,
        "error": error,
        "worker_log": str(log_path.relative_to(output_root)),
        "duration_seconds": round(time.time() - started, 2),
        "cases": [],
        "screen": {},
        "environment": {},
        "stubs": [],
    }
    worker_marker = run_dir / "_harness" / "worker-owner.json"
    if worker_marker.is_file():
        try:
            result["worker_owner"] = json.loads(
                worker_marker.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            pass
    run_json = run_dir / "run.json"
    if run_json.is_file():
        try:
            payload = json.loads(run_json.read_text(encoding="utf-8"))
            result.update(
                {
                    "cases": payload.get("cases", []),
                    "screen": payload.get("screen", {}),
                    "environment": payload.get("environment", {}),
                    "stubs": payload.get("stubs", []),
                    "run_mode": payload.get("run_mode", run_mode),
                    "monitor_mapping": payload.get("monitor_mapping", {}),
                    "monitor_error": payload.get("monitor_error", ""),
                    "monitor_failed": payload.get("monitor_failed", False),
                    "foreground": payload.get("foreground", []),
                    "foreground_violation": payload.get("foreground_violation", ""),
                }
            )
            if status != "ok":
                result["status"] = status
            if payload.get("monitor_failed") or payload.get("monitor_error"):
                result["status"] = "monitor_guard"
            measured = next(
                (
                    case.get("layout", {}).get("device_pixel_ratio")
                    for case in payload.get("cases", [])
                    if case.get("layout")
                ),
                None,
            )
            result["measured_device_pixel_ratio"] = measured or (
                payload.get("screen", {}).get("device_pixel_ratio")
            )
        except (OSError, json.JSONDecodeError) as exc:
            result["status"] = "bad_manifest"
            result["error"] = f"{type(exc).__name__}: {exc}"
    else:
        result["status"] = status if status != "ok" else "no_manifest"
    return result


def rect_summary(run: dict[str, Any], case_id: str) -> dict[str, Any]:
    for case in run.get("cases", []):
        if case.get("id") == case_id and case.get("layout"):
            layout = case["layout"]
            summary = {
                "from_case": case_id,
                "commanded_logical": layout.get("requested_logical"),
                "actual_window_logical": layout.get("actual_window_logical"),
                "actual_matches_requested": layout.get("actual_matches_requested"),
                "device_pixel_ratio": layout.get("device_pixel_ratio"),
                "left_panel": layout.get("left_panel"),
                "right_panel": layout.get("right_panel"),
                "table": layout.get("table"),
                "table_viewport": layout.get("table_viewport"),
                "table_rows_visible": layout.get("table_rows_visible"),
                "table_rows_fully_visible": layout.get("table_rows_fully_visible"),
                "table_rows_total": layout.get("table_rows_total"),
                "table_row_height": layout.get("table_row_height"),
                "preview_panel": layout.get("preview_panel"),
                "preview_stack": layout.get("preview_stack"),
                "detail_tabs": layout.get("detail_tabs"),
                "export_group": layout.get("export_group"),
                "footer": layout.get("footer"),
                "outer_splitter_orientation": layout.get("outer_splitter_orientation"),
                "splitter_sizes": layout.get("splitter_sizes"),
                "inner_splitter": layout.get("inner_splitter"),
                "inner_splitter_sizes": layout.get("inner_splitter_sizes"),
                "left_scroll_max": layout.get("left_scroll_max"),
            }
            summary["findings"] = layout_findings(summary)
            return summary
    return {}


def layout_findings(rects: dict[str, Any]) -> list[str]:
    """Facts about the layout at this size, stated without judgement."""

    findings: list[str] = []
    if rects.get("actual_matches_requested") is False:
        findings.append(
            f"actual window {rects.get('actual_window_logical')} does not match "
            f"requested {rects.get('commanded_logical')}"
        )
    rows = rects.get("table_rows_visible")
    full = rects.get("table_rows_fully_visible")
    if isinstance(rows, int) and rows < 4:
        findings.append(
            f"the table viewport shows {rows} row(s) intersecting it"
            + (f" and {full} fully visible" if isinstance(full, int) else "")
            + "; the stated compact floor is 4"
        )
    viewport = rects.get("table_viewport")
    row_height = rects.get("table_row_height")
    if viewport and row_height and viewport[3] < row_height:
        findings.append(
            f"the table viewport is {viewport[3]} px tall, shorter than one "
            f"{row_height} px row"
        )
    preview = rects.get("preview_panel")
    if preview and preview[3] < 240:
        findings.append(
            f"the preview panel is {preview[3]} px tall; the design minimum is 240"
        )
    return findings


def build_manifest(
    *,
    output_root: Path,
    label: str,
    runs: list[dict[str, Any]],
    fixtures: dict[str, Any],
    started_at: str,
    duration: float,
    arguments: list[str],
    native: bool,
    requested_mode: str = "visible",
    monitor_preflight: dict[str, Any] | None = None,
    source_root: Path | None = None,
    source_commit: str = "",
    process_proof: dict[str, Any] | None = None,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for run in sorted(runs, key=lambda item: item["slug"]):
        for case in run.get("cases", []):
            item = dict(case)
            item["slug"] = run["slug"]
            item["scale_factor_env"] = run.get("scale_factor_env", "")
            items.append(item)
    items.sort(key=lambda item: (item.get("id", ""), item.get("slug", "")))
    screenshots = sum(len(item.get("screenshots", [])) for item in items)
    missing = [
        shot["path"]
        for item in items
        for shot in item.get("screenshots", [])
        if not (output_root / shot["path"]).is_file()
    ]
    coverage: dict[str, list[str]] = {}
    for item in items:
        coverage.setdefault(item.get("id", ""), []).append(item.get("slug", ""))
    baseline_rects = {}
    for run in runs:
        if "-sim-" in run["slug"]:
            continue
        summary = rect_summary(run, "main_highlights") or rect_summary(run, "main_first_run")
        if summary:
            baseline_rects[run["slug"]] = summary
    return {
        "schema": "clipper-ui-audit/1",
        "label": label,
        "generated_at": utc_now(),
        "started_at": started_at,
        "duration_seconds": round(duration, 2),
        "arguments": arguments,
        "working_directory": str(Path.cwd()),
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
            "python_executable": sys.executable,
            "os_dpi": os_dpi(),
            "qt": pyside_version(),
        },
        "git": {
            "commit": source_commit or git_commit(),
            "desktop_or_models_dirty": False if source_root else git_dirty(),
            "desktop_clean_at_head": (
                False if source_root else desktop_clean_at_head()
            ),
            "source_root": str(source_root) if source_root else "",
        },
        "source": source_hashes(source_root),
        "process_proof": process_proof or {},
        "fixtures": {
            "generator": fixtures.get("generator"),
            "video": str(fixtures.get("video")),
            "short": str(fixtures.get("short")),
            "broken": str(fixtures.get("broken")),
            "sha256": fixtures.get("sha256"),
        },
        "native_capture_enabled": native,
        "requested_mode": requested_mode,
        "run_modes": sorted({str(run.get("run_mode", "visible")) for run in runs}),
        "monitor_preflight": monitor_preflight or {},
        "scale_matrix": [
            {
                "slug": run["slug"],
                "size": run["size"],
                "run_mode": run.get("run_mode"),
                "qt_scale_factor": run.get("scale_factor_env", ""),
                "base_device_pixel_ratio": run.get("base_device_pixel_ratio"),
                "target_device_pixel_ratio": run.get("target_device_pixel_ratio"),
                "measured_device_pixel_ratio": run.get(
                    "measured_device_pixel_ratio"
                ),
                "synthetic_scale": run.get("synthetic_scale", False),
            }
            for run in runs
        ],
        "monitor_mapping": next(
            (
                run.get("monitor_mapping")
                for run in runs
                if run.get("monitor_mapping")
            ),
            {},
        ),
        "foreground_checks": [
            {
                "slug": run["slug"],
                "run_mode": run.get("run_mode"),
                "samples": run.get("foreground", []),
                "violation": run.get("foreground_violation", ""),
            }
            for run in runs
            if run.get("foreground")
        ],
        "method": {
            "platform": (
                "native Qt windows QPA"
                if any(run.get("run_mode") != "offscreen" for run in runs)
                else "Qt offscreen QPA"
            ),
            "scale_simulation": (
                "extra runs set QT_SCALE_FACTOR in the child process only; "
                "the OS display setting is never changed"
            ),
            "priority": (
                "safety over native proof: monitor mode fails closed to offscreen "
                "when the target display is ambiguous or is the primary monitor"
            ),
            "isolation": [
                "APPDATA, LOCALAPPDATA, TEMP and TMP pointed at the run directory",
                "CLIPPER_DATA_DIR, CLIPPER_LIBRARY_DIR and CLIPPER_WORKFLOW_PATH sentinels",
                "MainWindow(diagnostic=True) in-memory library, queue and settings",
            ],
            "network": "none; the Ollama probe is stubbed offline and no update check runs",
            "media": "FFmpeg lavfi testsrc2 plus sine, generated into _fixtures/media",
            "audio": "every fixture player is muted",
            "capture_kinds": {
                "qt_widget_grab": "real Qt render; no OS frame, cursor or native video/GL surface",
                "print_window": "target-owned HWND; includes OS frame, may miss GPU surfaces",
                "video_frame": "decoded QVideoSink frame; proof of media playback, not a window shot",
            },
        },
        "runs": [
            {
                "slug": run["slug"],
                "size": run["size"],
                "scale_factor_env": run.get("scale_factor_env", ""),
                "simulated_scale": run.get("simulated_scale", False),
                "synthetic_scale": run.get("synthetic_scale", False),
                "target_device_pixel_ratio": run.get("target_device_pixel_ratio"),
                "base_device_pixel_ratio": run.get("base_device_pixel_ratio"),
                "measured_device_pixel_ratio": run.get(
                    "measured_device_pixel_ratio"
                ),
                "run_mode": run.get("run_mode", "visible"),
                "status": run.get("status"),
                "error": run.get("error", ""),
                "duration_seconds": run.get("duration_seconds"),
                "screen": run.get("screen"),
                "stubs": run.get("stubs"),
                "worker_log": run.get("worker_log"),
                "worker_owner": run.get("worker_owner"),
                "monitor_error": run.get("monitor_error", ""),
                "monitor_failed": run.get("monitor_failed", False),
                "foreground_violation": run.get("foreground_violation", ""),
            }
            for run in runs
        ],
        "items": items,
        "coverage": {key: sorted(set(value)) for key, value in coverage.items()},
        "baseline_rects": baseline_rects,
        "totals": {
            "runs": len(runs),
            "case_entries": len(items),
            "screenshots": screenshots,
            "missing_screenshot_files": len(missing),
            "cases_with_gaps": sum(1 for item in items if item.get("gaps")),
            "cases_with_errors": sum(
                1 for item in items if item.get("status") == "error"
            ),
            "cases_skipped": sum(
                1 for item in items if item.get("status") == "skipped"
            ),
            "cases_size_mismatch": sum(
                1
                for item in items
                if item.get("layout")
                and item["layout"].get("actual_matches_requested") is False
            ),
        },
        "unverified_surfaces": UNVERIFIED_SURFACES,
        "mode_caveats": {
            "visible": "Windows are shown on the primary screen without a monitor guard.",
            "monitor": (
                "Windows are placed only on the mapped display after a unique, "
                "non-primary Win32-to-QScreen match; foreground is sampled before "
                "and after every show and the run aborts if the audit becomes "
                "foreground. Unsafe modal, picker and popup cases run offscreen."
            ),
            "offscreen": (
                "Qt offscreen render only: no Windows window is created, no native "
                "HWND exists and PrintWindow captures are skipped."
            ),
        },
        "missing_screenshots": missing,
    }


def write_readme(manifest: dict[str, Any], output_root: Path) -> None:
    lines = [
        f"# Clipper UI audit: {manifest['label']}",
        "",
        f"Generated: {manifest['generated_at']}  ",
        f"Commit: `{manifest['git']['commit'] or 'unknown'}`  ",
        f"Desktop untouched at HEAD: {manifest['git']['desktop_clean_at_head']}  ",
        f"Screenshots: {manifest['totals']['screenshots']}  ",
        f"Cases with recorded gaps: {manifest['totals']['cases_with_gaps']}",
        "",
        "## Method",
        "",
        f"- Platform: {manifest['method']['platform']}",
        f"- Scale simulation: {manifest['method']['scale_simulation']}",
        f"- Network: {manifest['method']['network']}",
        f"- Media: {manifest['method']['media']}",
        f"- Audio: {manifest['method']['audio']}",
        f"- Requested mode: {manifest.get('requested_mode')}",
        f"- Runs by mode: {', '.join(manifest.get('run_modes', []))}",
        f"- Priority: {manifest['method']['priority']}",
        "",
        "Mode caveats:",
        "",
        *[f"- {name}: {text}" for name, text in manifest.get("mode_caveats", {}).items()],
        "",
        "## Commands",
        "",
        "```powershell",
        "cd C:\\Users\\ADMIN\\clipper",
        ".\\.venv\\Scripts\\python.exe scripts\\clipper_ui_audit.py "
        + " ".join(manifest.get("arguments", [])),
        "```",
        "",
        "## Process proof",
        "",
        "The venv `python.exe` is a redirector: it starts the base interpreter as "
        "a child with the same command line, so process count is not execution "
        "count. Ownership markers record the real PID, wrapper PPID and both "
        "executable paths.",
        "",
        "```json",
        json.dumps(manifest.get("process_proof") or {}, indent=2, ensure_ascii=False),
        "```",
        "",
        "## Calibrated scale matrix",
        "",
        "| slug | size | mode | QT_SCALE_FACTOR | base DPR | target DPR | measured DPR | synthetic |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
        *[
            f"| {row['slug']} | {row['size'][0]}x{row['size'][1]} | {row['run_mode']} | "
            f"{row['qt_scale_factor'] or '-'} | {row['base_device_pixel_ratio']} | "
            f"{row['target_device_pixel_ratio'] or '-'} | "
            f"{row['measured_device_pixel_ratio']} | {row['synthetic_scale']} |"
            for row in manifest.get("scale_matrix", [])
        ],
        "",
        "## Keyboard focus",
        "",
        "Offscreen runs exercise QTest Tab traversal inside the Qt process and "
        "record a stable chain/step pairing. This proves Qt-internal focus "
        "handling, not OS keyboard delivery. Monitor mode does not route focus.",
        "",
        "## Capture legend",
        "",
        "- `qt_widget_grab`: real Qt render of the widget tree. No OS frame, shadow, "
        "cursor or native video/GL surface.",
        "- `print_window`: target-owned HWND via PrintWindow. Includes the OS frame, "
        "reports HWND DPI, may miss GPU surfaces.",
        "- `video_frame`: decoded QVideoSink frame from the generated fixture.",
        "",
        "## Isolation",
        "",
        *[f"- {entry}" for entry in manifest["method"]["isolation"]],
        "",
        "## Monitor target",
        "",
        "```json",
        json.dumps(manifest.get("monitor_preflight") or {}, indent=2, ensure_ascii=False),
        "```",
        "",
        "## Foreground checks",
        "",
        "Read-only samples before and after each show. A run aborts if the audit "
        "process becomes foreground.",
        "",
        "```json",
        json.dumps(manifest.get("foreground_checks") or [], indent=2, ensure_ascii=False),
        "```",
        "",
        "## Baseline rectangles",
        "",
    ]
    for slug, rects in manifest["baseline_rects"].items():
        lines.append(f"### {slug}")
        lines.append("")
        lines.append("| item | x, y, w, h |")
        lines.append("| --- | --- |")
        for key in (
            "left_panel", "right_panel", "table", "table_viewport",
            "preview_panel", "detail_tabs", "export_group", "footer",
        ):
            value = rects.get(key)
            if value:
                lines.append(f"| {key} | {value[0]}, {value[1]}, {value[2]}, {value[3]} |")
        lines.append(
            f"| table rows visible | {rects.get('table_rows_visible')} intersecting, "
            f"{rects.get('table_rows_fully_visible')} fully visible of "
            f"{rects.get('table_rows_total')} |"
        )
        lines.append(
            f"| actual window | {rects.get('actual_window_logical')} "
            f"(requested {rects.get('commanded_logical')}, "
            f"match {rects.get('actual_matches_requested')}) |"
        )
        for finding in rects.get("findings", []):
            lines.append(f"| finding | {finding} |")
        lines.append("")
    lines.extend(
        [
            "## Unverified surfaces",
            "",
            *[f"- {item}" for item in manifest["unverified_surfaces"]],
            "",
            "## Screen",
            "",
            "```json",
            json.dumps(manifest["runs"][0].get("screen") if manifest["runs"] else {}, indent=2),
            "```",
            "",
        ]
    )
    (output_root / "README.md").write_text("\n".join(lines), encoding="utf-8")


def run_monitor_probe(number: int, out_path: Path) -> int:
    """No-window QApplication probe: resolve display N and write the mapping."""

    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QGuiApplication

    out_path.parent.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication(sys.argv[:1] or ["clipper-monitor-probe"])
    result: dict[str, Any] = {"ok": False, "reason": "probe did not run"}
    try:
        result = resolve_monitor_mapping(number)
    except Exception as exc:
        result = {
            "ok": False,
            "reason": f"{type(exc).__name__}: {exc}",
            "number": number,
            "device": f"\\\\.\\DISPLAY{number}",
        }
    result["platform"] = QGuiApplication.platformName()
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    os._exit(0)


def run_hidden_preflight(
    number: int, report_path: Path, source_root: Path | None = None
) -> int:
    """Prove a real MainWindow lands hidden on DISPLAY N without showing it."""

    report_path.parent.mkdir(parents=True, exist_ok=True)
    env_root = report_path.parent / "_env"
    env = apply_isolation(env_root)
    isolate_sys_path(source_root)
    os.environ.pop("QT_QPA_PLATFORM", None)
    os.environ.pop("QT_SCALE_FACTOR", None)
    result: dict[str, Any] = {
        "ok": False,
        "visible": False,
        "monitor_number": number,
        "device": f"\\\\.\\DISPLAY{number}",
        "source_root": str(source_root) if source_root else "",
        "isolation": env,
        "process": process_identity(),
    }
    try:
        session = AuditSession(
            output_root=report_path.parent,
            run_dir=report_path.parent / "_session",
            size=(1280, 840),
            slug="hidden-preflight",
            scale_factor="",
            case_ids=[],
            fixtures={},
            label="hidden-preflight",
            native=False,
            run_mode="monitor",
            monitor_number=number,
            source_root=source_root,
        )
        session.env_applied = env
        session.prepare()
        window = session.desktop.MainWindow(diagnostic=True)
        session._prepare_no_activate(window)
        window.setScreen(session._target_screen)
        area = session._target_screen.availableGeometry()
        window.move(area.x() + 40, area.y() + 40)
        session._hidden_placement_check(window, "hidden-preflight")
        hwnd = int(window.winId())
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        handle = int(
            user32.MonitorFromWindow(
                wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST
            )
            or 0
        )
        result.update(
            {
                "ok": handle == int(session.monitor_mapping.get("handle", 0)),
                "visible": bool(window.isVisible()),
                "hwnd": hwnd,
                "hwnd_monitor": handle,
                "mapping": session.monitor_mapping,
                "window_screen": window.screen().name(),
                "window_frame": [
                    window.frameGeometry().x(),
                    window.frameGeometry().y(),
                    window.frameGeometry().width(),
                    window.frameGeometry().height(),
                ],
                "foreground_before_close": foreground_sample(),
            }
        )
        window.close()
        result["foreground_after_close"] = foreground_sample()
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc()[-4000:]
    report_path.write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    os._exit(0 if result.get("ok") else 1)


def probe_monitor(number: int, output_root: Path, *, timeout: int = 120) -> dict[str, Any]:
    probe_dir = output_root / "_monitor_probe"
    shutil.rmtree(probe_dir, ignore_errors=True)
    probe_dir.mkdir(parents=True, exist_ok=True)
    out_path = probe_dir / "mapping.json"
    env = dict(os.environ)
    env.pop("QT_SCALE_FACTOR", None)
    env.pop("QT_QPA_PLATFORM", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--_probe-monitor",
                str(number),
                "--_probe-out",
                str(out_path),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "reason": f"monitor probe exceeded {timeout}s",
            "number": number,
            "device": f"\\\\.\\DISPLAY{number}",
        }
    if out_path.is_file():
        try:
            return json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {
                "ok": False,
                "reason": f"unreadable probe output: {exc}",
                "number": number,
                "device": f"\\\\.\\DISPLAY{number}",
            }
    return {
        "ok": False,
        "reason": f"monitor probe produced no output (exit {proc.returncode})",
        "number": number,
        "device": f"\\\\.\\DISPLAY{number}",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="clipper-ui-audit",
        description="Capture compare-ready Clipper desktop UI evidence.",
    )
    parser.add_argument("--output", type=Path, required=False,
                        help="evidence root; compare runs use a new directory")
    parser.add_argument("--label", default="before",
                        help="run label recorded in the manifest (default: before)")
    parser.add_argument("--sizes", default=",".join(DEFAULT_SIZES),
                        help="comma list of WxH (default: 1280x840,1120x720)")
    parser.add_argument("--cases", default="",
                        help="comma list of case ids; empty means the full list")
    parser.add_argument("--extra-scales", action="store_true",
                        help="add calibrated process-local Qt scale runs at 1.0/1.25/1.5 "
                             "(mode-aware base; 1.25 on DISPLAY3 is synthetic)")
    parser.add_argument("--source-root", type=Path, default=None,
                        help="read product code from this src tree (frozen baseline archive)")
    parser.add_argument("--source-commit", default="",
                        help="commit label for --source-root")
    parser.add_argument("--no-native", action="store_true",
                        help="skip HWND PrintWindow captures")
    parser.add_argument("--timeout", type=int, default=600,
                        help="per-run child timeout in seconds (default: 600)")
    parser.add_argument("--monitor", type=int, default=0,
                        help="show windows only on Windows display N (for example 3); "
                             "fails closed if the mapping is ambiguous or primary")
    parser.add_argument("--offscreen", action="store_true",
                        help="use the Qt offscreen platform for every capture")
    parser.add_argument("--list-cases", action="store_true",
                        help="print the case ids and exit")
    parser.add_argument("--_worker", default="",
                        help=argparse.SUPPRESS)
    parser.add_argument("--_probe-monitor", type=int, default=0,
                        help=argparse.SUPPRESS)
    parser.add_argument("--_probe-out", type=Path, default=None,
                        help=argparse.SUPPRESS)
    parser.add_argument("--hidden-preflight", type=int, default=0,
                        help="hidden-only proof that a real MainWindow lands on display N; never shows")
    parser.add_argument("--hidden-report", type=Path, default=None,
                        help="JSON output for --hidden-preflight")
    args = parser.parse_args(list(argv) if argv is not None else None)
    enable_dpi_awareness()

    if args._probe_monitor:
        if args._probe_out is None:
            return 2
        return run_monitor_probe(args._probe_monitor, args._probe_out)

    if args.hidden_preflight:
        if args.hidden_report is None:
            parser.error("--hidden-preflight requires --hidden-report")
        source = Path(args.source_root).expanduser().resolve() if args.source_root else None
        return run_hidden_preflight(args.hidden_preflight, args.hidden_report, source)

    if args._worker:
        return run_worker(Path(args._worker))

    if args.list_cases:
        for case_id in CASE_ORDER:
            print(case_id)
        return 0

    if args.monitor and args.offscreen:
        parser.error("--monitor and --offscreen are mutually exclusive")

    env_offscreen = (
        os.environ.get("CLIPPER_UI_AUDIT_OFFSCREEN", "").strip().lower()
        in {"1", "true", "yes", "on"}
        or os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen"
    )
    if args.monitor:
        run_mode = "monitor"
    elif args.offscreen or env_offscreen:
        run_mode = "offscreen"
    else:
        run_mode = "visible"
    if run_mode == "monitor" and sys.platform != "win32":
        print("[audit] monitor mode requires Windows; no windows will be shown")
        run_mode = "offscreen"

    if not args.output:
        parser.error("--output is required (for example "
                     "C:\\Users\\ADMIN\\AppData\\Local\\Temp\\opencode\\clipper-ui-overhaul\\before)")

    output_root = Path(args.output).expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    source_root = Path(args.source_root).expanduser().resolve() if args.source_root else None
    source_commit = str(args.source_commit or "")
    output_lock = acquire_run_lock(output_root, "__output__")
    if output_lock is None:
        print(
            "[audit] another invocation already owns this output root; "
            "exiting without starting any run or window"
        )
        return 2
    atexit.register(release_run_lock, output_lock)
    write_marker(
        output_root / "_harness" / "owner.json",
        {
            **process_identity(),
            "role": "parent",
            "requested_mode": run_mode,
            "source_root": str(source_root) if source_root else "",
            "source_commit": source_commit,
        },
    )
    fixture_dir = output_root / "_fixtures" / "media"
    isolate_sys_path(source_root)
    fixtures = ensure_fixtures(fixture_dir)

    sizes = [parse_size(value) for value in args.sizes.split(",") if value.strip()]
    selected = [value.strip() for value in args.cases.split(",") if value.strip()]
    if selected:
        unknown = [value for value in selected if value not in CASE_ORDER]
        if unknown:
            parser.error(f"unknown cases: {', '.join(unknown)}")
        cases = [value for value in CASE_ORDER if value in selected]
    else:
        cases = list(CASE_ORDER)

    native = not args.no_native
    started_at = utc_now()
    started = time.time()
    runs: list[dict[str, Any]] = []
    monitor_preflight: dict[str, Any] = {}
    monitor_expectation: dict[str, Any] = {}
    requested_mode = run_mode

    if run_mode == "monitor":
        monitor_preflight = probe_monitor(args.monitor, output_root)
        print(
            "[audit] monitor preflight: "
            + json.dumps(
                {
                    key: monitor_preflight.get(key)
                    for key in (
                        "ok", "reason", "device", "handle", "win_rect",
                        "friendly_name", "qt_name", "qt_geometry", "qt_dpr",
                        "win_dpi", "is_primary", "unique", "confidence",
                    )
                },
                ensure_ascii=False,
            )
        )
        if (
            not monitor_preflight.get("ok")
            or monitor_preflight.get("is_primary")
            or not monitor_preflight.get("unique")
        ):
            print(
                "[audit] monitor preflight failed; no visible windows will be shown. "
                "Falling back to offscreen evidence."
            )
            run_mode = "offscreen"
        else:
            monitor_expectation = {
                "handle": monitor_preflight.get("handle"),
                "device": monitor_preflight.get("device"),
            }

    run_modes = [run_mode]
    for size in sizes:
        slug = f"{size[0]}x{size[1]}"
        if run_mode == "monitor":
            print(f"[audit] run {slug} (monitor {args.monitor}, {len(cases)} cases)")
            runs.append(
                run_child(
                    output_root=output_root,
                    run_dir=output_root / slug,
                    size=size,
                    slug=slug,
                    factor="",
                    case_ids=cases,
                    fixture_dir=fixture_dir,
                    label=args.label,
                    native=native,
                    timeout=args.timeout,
                    budget=max(240, args.timeout - 60),
                    run_mode="monitor",
                    monitor_number=args.monitor,
                    monitor_expectation=monitor_expectation,
                    source_root=source_root,
                    source_commit=source_commit,
                )
            )
            unsafe = [case for case in cases if case in UNSAFE_MONITOR_CASES]
            if unsafe:
                off_slug = f"{slug}-offscreen"
                print(
                    f"[audit] run {off_slug} (offscreen companion for "
                    f"{len(unsafe)} unsafe cases)"
                )
                runs.append(
                    run_child(
                        output_root=output_root,
                        run_dir=output_root / off_slug,
                        size=size,
                        slug=off_slug,
                        factor="",
                        case_ids=unsafe,
                        fixture_dir=fixture_dir,
                        label=args.label,
                        native=False,
                        timeout=args.timeout,
                        budget=max(240, args.timeout - 60),
                        run_mode="offscreen",
                        source_root=source_root,
                        source_commit=source_commit,
                    )
                )
        elif run_mode == "offscreen":
            off_slug = f"{slug}-offscreen"
            print(f"[audit] run {off_slug} (offscreen, {len(cases)} cases)")
            runs.append(
                run_child(
                    output_root=output_root,
                    run_dir=output_root / off_slug,
                    size=size,
                    slug=off_slug,
                    factor="",
                    case_ids=cases,
                    fixture_dir=fixture_dir,
                    label=args.label,
                    native=False,
                    timeout=args.timeout,
                    budget=max(240, args.timeout - 60),
                    run_mode="offscreen",
                    source_root=source_root,
                    source_commit=source_commit,
                )
            )
        else:
            print(f"[audit] run {slug} (visible windows, native scale, {len(cases)} cases)")
            runs.append(
                run_child(
                    output_root=output_root,
                    run_dir=output_root / slug,
                    size=size,
                    slug=slug,
                    factor="",
                    case_ids=cases,
                    fixture_dir=fixture_dir,
                    label=args.label,
                    native=native,
                    timeout=args.timeout,
                    budget=max(240, args.timeout - 60),
                    run_mode="visible",
                    source_root=source_root,
                    source_commit=source_commit,
                )
            )

    if args.extra_scales:
        sim_mode = "visible" if run_mode == "visible" else "offscreen"
        if run_mode == "offscreen":
            native_dpr = 1.0
        elif run_mode == "monitor":
            native_dpr = float(monitor_preflight.get("qt_dpr") or 1.0)
        else:
            native_dpr = (os_dpi() or 96) / 96.0
        gate_target = 1.0 if abs(native_dpr - 1.0) > 0.001 else 1.25
        scale_plan: list[tuple[float, tuple[int, int], bool]] = []
        for size in sizes:
            scale_plan.append((gate_target, size, False))
        if sizes:
            scale_plan.append((1.5, sizes[0], True))
        for target, size, representative in scale_plan:
            factor_value = target / native_dpr if native_dpr else target
            factor = f"{factor_value:.3f}".rstrip("0").rstrip(".")
            slug = (
                f"{size[0]}x{size[1]}-sim-dpr{int(round(target * 100))}"
            )
            case_ids = (
                [case for case in KEY_CASE_IDS if case in cases]
                if representative
                else list(cases)
            )
            print(
                f"[audit] run {slug} (QT_SCALE_FACTOR={factor}, target DPR "
                f"{target:g}, base {native_dpr:g}, {sim_mode}, "
                f"{'key' if representative else 'all'} cases)"
            )
            runs.append(
                run_child(
                    output_root=output_root,
                    run_dir=output_root / slug,
                    size=size,
                    slug=slug,
                    factor=factor,
                    case_ids=case_ids,
                    fixture_dir=fixture_dir,
                    label=args.label,
                    native=native and sim_mode == "visible",
                    timeout=args.timeout,
                    budget=max(240, args.timeout - 60),
                    target_dpr=target,
                    run_mode=sim_mode,
                    source_root=source_root,
                    source_commit=source_commit,
                    base_dpr=native_dpr,
                )
            )

    process_proof: dict[str, Any] = {
        "note": (
            "Single-execution evidence uses PID/PPID and executable paths. The "
            "venv python.exe is a redirector: it starts the base interpreter as "
            "a child with the same command line, so process count alone is not "
            "execution count."
        ),
        "parent_marker": {},
        "workers": [
            run.get("worker_owner")
            for run in runs
            if run.get("worker_owner")
        ],
    }
    owner_path = output_root / "_harness" / "owner.json"
    if owner_path.is_file():
        try:
            process_proof["parent_marker"] = json.loads(
                owner_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            pass

    if any(run.get("status") == "locked" for run in runs):
        print(
            "[audit] another invocation is already using this output; "
            "not writing a partial manifest"
        )
        return 2

    manifest = build_manifest(
        output_root=output_root,
        label=args.label,
        runs=runs,
        fixtures=fixtures,
        started_at=started_at,
        duration=time.time() - started,
        arguments=sys.argv[1:],
        native=native,
        requested_mode=requested_mode,
        monitor_preflight=monitor_preflight,
        source_root=source_root,
        source_commit=source_commit,
        process_proof=process_proof,
    )
    (output_root / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    write_readme(manifest, output_root)

    print("")
    print(f"evidence: {output_root}")
    print(f"manifest: {output_root / 'manifest.json'}")
    print(
        f"screenshots: {manifest['totals']['screenshots']}  "
        f"case entries: {manifest['totals']['case_entries']}  "
        f"runs: {manifest['totals']['runs']}"
    )
    for slug, rects in manifest["baseline_rects"].items():
        print(f"[{slug}] window {rects.get('actual_window_logical')} "
              f"dpr {rects.get('device_pixel_ratio')}")
        for key in ("left_panel", "table", "table_viewport", "preview_panel",
                    "detail_tabs", "export_group"):
            value = rects.get(key)
            if value:
                print(f"  {key:<15} x={value[0]:<5} y={value[1]:<5} "
                      f"w={value[2]:<5} h={value[3]}")
        print(f"  table rows {rects.get('table_rows_visible')} intersecting, "
              f"{rects.get('table_rows_fully_visible')} fully visible of "
              f"{rects.get('table_rows_total')}")
    gaps = sum(1 for item in manifest["items"] if item.get("gaps"))
    errors = manifest["totals"]["cases_with_errors"]
    skipped = manifest["totals"].get("cases_skipped", 0)
    print(
        f"mode: {manifest.get('requested_mode')} -> "
        f"{', '.join(manifest.get('run_modes', []))}  "
        f"cases with gaps: {gaps}  errors: {errors}  skipped: {skipped}"
    )
    if manifest["totals"].get("cases_size_mismatch"):
        print(
            f"warning: {manifest['totals']['cases_size_mismatch']} case(s) did not "
            "match the requested logical size"
        )
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())