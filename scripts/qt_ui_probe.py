"""In-process Qt widget capture and logical geometry/focus inspection.

Standalone helper for disposable UI fixtures.  It imports only the Python
standard library and PySide6 -- no application modules and no third-party
image library -- so it can be reused by any Qt project.

What the evidence means
-----------------------
* ``capture_widget`` renders the widget tree through Qt's own paint pipeline
  (``QWidget.grab``) and writes a PNG.  That is a real Qt render of styles,
  fonts and children that paint into the same backing store, on a real or an
  offscreen QPA platform.  It contains **no** native child surfaces (video,
  OpenGL/RHI, Qt Quick, WebEngine), no OS window frame/shadow and no cursor,
  and it does not prove that the window was composited on screen.
* ``capture_native_window`` is the Windows screen-side companion.  It grabs
  the top-level HWND with ``PrintWindow(PW_RENDERFULLCONTENT)`` and reports
  the HWND DPI.  A GPU/Qt surface can legitimately come back blank; the
  ``blank_suspect`` flag says so instead of calling it a render.
* All rectangles are Qt *logical* pixels relative to the inspected root.
  Device pixels and the device-pixel-ratio are reported next to them.

Warnings are deliberately conservative.  Hidden and non-current stacked
pages are treated as intentional, a widget scrolled out of its viewport is
recorded as scroll clipping rather than a defect, text is measured with the
widget's own font metrics, and line edits/combo boxes/spin boxes (which
scroll or elide by design) are never flagged.  Rich-text and wrapped labels
are skipped because their height, not their width, absorbs the text.

Video and other native surfaces need a different strategy and are only
*reported* here: a ``QVideoWidget``/OpenGL/Quick child is listed in
``native_surface_children`` and its pixels are known to be missing from a
widget grab.  Do not read a black rectangle in the PNG as an empty player.

This is a diagnostic probe for disposable fixtures, not a privacy filter:
text previews and PNG pixels can contain whatever is in the widget.
"""

from __future__ import annotations

import ctypes
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFontMetrics, QGuiApplication, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QStackedWidget,
    QWidget,
)

__all__ = [
    "capture_native_window",
    "capture_widget",
    "ensure_app",
    "inspect_focus_order",
    "inspect_widget",
]

OFFSCREEN_PLATFORMS = {"offscreen", "minimal", "vnc", "webgl"}
MAX_TEXT_PREVIEW = 60


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def ensure_app() -> QApplication:
    """Return the existing QApplication or create one (no event loop run)."""

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv[:1] or ["qt-ui-probe"])
    return app


def _platform_name() -> str:
    return QGuiApplication.platformName()


def _is_offscreen_platform() -> bool:
    return _platform_name().lower() in OFFSCREEN_PLATFORMS


def _dpr(widget: QWidget) -> float:
    try:
        return round(float(widget.devicePixelRatioF()), 4)
    except (AttributeError, RuntimeError):
        return 1.0


def _rect(r: QRect) -> list[int]:
    return [int(r.x()), int(r.y()), int(r.width()), int(r.height())]


def _rect_px(r: QRect, dpr: float) -> list[int]:
    return [
        int(round(r.x() * dpr)),
        int(round(r.y() * dpr)),
        int(round(r.width() * dpr)),
        int(round(r.height() * dpr)),
    ]


def _describe(widget: QWidget | None) -> str:
    """Stable human identifier: objectName plus class, optionally ancestor."""

    if widget is None:
        return "(none)"
    name = widget.objectName()
    label = widget.__class__.__name__
    return f"{label}#{name}" if name else label


def _path(widget: QWidget, root: QWidget | None = None) -> str:
    parts: list[str] = []
    node: QWidget | None = widget
    guard = 0
    while node is not None and guard < 100:
        parts.append(_describe(node))
        if node is root:
            break
        node = node.parentWidget()
        guard += 1
    return " / ".join(reversed(parts))


def _preview_text(value: str) -> str:
    value = " ".join(value.split())
    if len(value) > MAX_TEXT_PREVIEW:
        return value[: MAX_TEXT_PREVIEW - 1] + "\u2026"
    return value


def _widget_text(widget: QWidget) -> str:
    """Preview text only; user-editable content is redacted."""

    if isinstance(widget, QAbstractSpinBox):
        return f"<redacted:{len(widget.text())} chars>"
    if isinstance(widget, QComboBox):
        if widget.isEditable():
            edit = widget.lineEdit()
            return f"<redacted:{len(edit.text()) if edit else 0} chars>"
        return _preview_text(widget.currentText())
    if isinstance(widget, QLineEdit):
        return f"<redacted:{len(widget.text())} chars>"
    if isinstance(widget, (QLabel, QAbstractButton)):
        return _preview_text(widget.text())
    return ""


def _is_shown(widget: QWidget, root: QWidget) -> bool:
    try:
        return bool(widget.isVisibleTo(root))
    except RuntimeError:  # wrapped C++ object deleted
        return False


def _hidden_reason(widget: QWidget, root: QWidget) -> str:
    """Classify *why* a non-visible widget is not visible.

    An inactive stacked page is reported as intentional even for deep
    descendants, since the whole page is simply not the current one.
    """

    if not root.isVisible():
        return "root_not_shown"
    node: QWidget | None = widget
    guard = 0
    while node is not None and guard < 100:
        parent = node.parentWidget()
        if parent is not None and isinstance(parent, QStackedWidget):
            if parent.currentWidget() is not node:
                return "inactive_stacked_page"
        if node is root:
            break
        node = parent
        guard += 1
    node = widget
    guard = 0
    while node is not None and guard < 100:
        if node is not root and node.isHidden():
            return "hidden_ancestor" if node is not widget else "explicitly_hidden"
        if node is root:
            break
        node = node.parentWidget()
        guard += 1
    return "not_shown"


def _screen_info(widget: QWidget) -> dict[str, Any]:
    screen = widget.screen() or QGuiApplication.primaryScreen()
    if screen is None:
        return {}
    dpr = float(screen.devicePixelRatio())
    size = screen.size()
    return {
        "name": screen.name(),
        "logical_geometry": _rect(screen.geometry()),
        "logical_available_geometry": _rect(screen.availableGeometry()),
        "device_pixel_ratio": round(dpr, 4),
        "physical_size": [
            int(round(size.width() * dpr)),
            int(round(size.height() * dpr)),
        ],
    }


def _unique_colours(image: QImage, *, limit: int = 4096, samples: int = 512) -> int:
    """Coarse colour count; stops early once it is clearly not blank."""

    if image.isNull() or image.width() == 0 or image.height() == 0:
        return 0
    image = image.convertToFormat(QImage.Format_ARGB32)
    step = max(1, int(((image.width() * image.height()) / samples) ** 0.5))
    seen: set[int] = set()
    for y in range(0, image.height(), step):
        for x in range(0, image.width(), step):
            seen.add(image.pixel(x, y))
            if len(seen) > limit:
                return len(seen)
    return len(seen)


def _image_summary(image: QImage) -> dict[str, Any]:
    if image.isNull():
        return {"size": [0, 0], "unique_colours": 0, "blank_suspect": True}
    colours = _unique_colours(image)
    return {
        "size": [int(image.width()), int(image.height())],
        "unique_colours": colours,
        "blank_suspect": colours <= 1,
    }


# --------------------------------------------------------------------------
# widget capture (Qt paint pipeline)
# --------------------------------------------------------------------------

def _widget_classes(widget: QWidget) -> set[str]:
    return {cls.__name__ for cls in type(widget).__mro__}


def _native_surface_children(root: QWidget) -> list[str]:
    """Widgets whose pixels are not produced by the widget paint pipeline."""

    markers = {
        "QOpenGLWidget",
        "QQuickWidget",
        "QRhiWidget",
        "QVideoWidget",
        "QWebEngineView",
        "QCanvas",
        "QAbstractOpenGLFunctions",
    }
    found: list[str] = []
    for child in [root, *root.findChildren(QWidget)]:
        names = _widget_classes(child)
        if names & markers:
            found.append(_path(child, root))
    return found


def _pump(wait_ms: int) -> None:
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
    if wait_ms > 0:
        QTest.qWait(wait_ms)
        if app is not None:
            app.processEvents()


def capture_widget(
    widget: QWidget,
    path: Path,
    *,
    show: bool = False,
    wait_ms: int = 0,
) -> dict[str, Any]:
    """Render *widget* with ``QWidget.grab`` and save it as a PNG at *path*.

    This always repaints the widget tree into an offscreen pixmap with the
    real style, fonts and child painting; it is *not* a screen copy and never
    contains native child surfaces.  ``show=True`` shows an unshown widget
    first so the render reflects its on-screen size and layout.  Whether that
    render is a real Windows Qt window or an offscreen QPA paint is reported
    as ``platform`` / ``offscreen_platform``.
    """

    ensure_app()
    path = Path(path)
    shown_now = False
    if show and not widget.isVisible():
        widget.show()
        shown_now = True
    if widget.width() <= 0 or widget.height() <= 0:
        widget.adjustSize()
    _pump(wait_ms)

    dpr = _dpr(widget)
    pixmap = widget.grab()
    image = pixmap.toImage()
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = bool(image.save(str(path), "PNG"))
    summary = _image_summary(image)
    native = _native_surface_children(widget)
    offscreen = _is_offscreen_platform()

    caveats: list[str] = []
    if offscreen:
        caveats.append(
            "offscreen QPA platform: the render is not a real Windows window"
        )
    if not widget.isVisible():
        caveats.append("widget was never shown; in-process render only")
    if native:
        caveats.append(
            "native child surfaces are absent from a widget grab: " + ", ".join(native)
        )
    caveats.append("no OS frame, shadow, cursor, or compositing is included")

    result: dict[str, Any] = {
        "ok": saved,
        "render": "qt_widget_grab",
        "path": str(path),
        "bytes": path.stat().st_size if path.exists() else 0,
        "image_size": summary["size"],
        "unique_colours": summary["unique_colours"],
        "blank_suspect": summary["blank_suspect"],
        "platform": _platform_name(),
        "offscreen_platform": offscreen,
        "device_pixel_ratio": dpr,
        "screen": _screen_info(widget),
        "widget_logical_rect": _rect(widget.rect()),
        # Qt's backing store is ceil(logical * DPR); rounding would be 1px off
        # at fractional scales (e.g. 418 * 1.25 = 522.5 -> 523 device px).
        "widget_device_size": [
            int(math.ceil(widget.width() * dpr)),
            int(math.ceil(widget.height() * dpr)),
        ],
        "shown_for_capture": shown_now,
        "widget_visible_to_screen": widget.isVisible(),
        "native_surface_children": native,
        "caveats": caveats,
        "warnings": [],
    }
    if summary["blank_suspect"]:
        result["warnings"].append("captured image is a single flat colour")
    if not saved:
        result["warnings"].append("PNG could not be written")
    return result


# --------------------------------------------------------------------------
# native window capture (Windows screen side)
# --------------------------------------------------------------------------

class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]


def capture_native_window(
    widget: QWidget,
    path: Path,
    *,
    flags: int = 2,
) -> dict[str, Any]:
    """Capture the top-level HWND with ``PrintWindow`` and save a PNG.

    This is the OS-window view of the same widget: frame included, native
    child surfaces possibly present, DPI reported by the HWND itself.  A
    DirectComposition/GPU surface may still come back blank, which is
    reported via ``blank_suspect`` rather than passed off as a render.
    """

    ensure_app()
    path = Path(path)
    result: dict[str, Any] = {
        "ok": False,
        "render": "print_window",
        "path": str(path),
        "flags": flags,
        "blank_suspect": None,
        "caveats": [],
        "warnings": [],
    }
    if sys.platform != "win32":
        result["warnings"].append("PrintWindow capture is Windows-only")
        return result
    if _is_offscreen_platform():
        result["caveats"].append(
            "offscreen QPA platform: there is no real HWND to capture"
        )
        result["warnings"].append("no native window exists on this platform")
        return result

    window = widget.window()
    if not window.isVisible():
        window.show()
    _pump(0)

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hwnd = int(window.winId())
    result["hwnd"] = hwnd

    rect = ctypes.create_string_buffer(16)
    user32.GetWindowRect(ctypes.c_void_p(hwnd), rect)
    left, top, right, bottom = ctypes.cast(rect, ctypes.POINTER(ctypes.c_int32))[0:4]
    width, height = right - left, bottom - top
    result["window_rect"] = [int(left), int(top), int(right - left), int(bottom - top)]

    try:
        dpi = int(user32.GetDpiForWindow(ctypes.c_void_p(hwnd)))
    except (AttributeError, OSError):
        dpi = 0
    result["window_dpi"] = dpi
    result["window_scale"] = round(dpi / 96.0, 4) if dpi else None
    if dpi:
        # GetWindowRect is physical when the process is per-monitor DPI aware,
        # which Qt makes it; convert so it can be compared with Qt logical px.
        logical = [int(round(width * 96.0 / dpi)), int(round(height * 96.0 / dpi))]
        result["window_rect_units"] = "physical"
        result["logical_estimate"] = logical

    if width <= 0 or height <= 0:
        result["warnings"].append("window has no area")
        return result

    hdc_window = user32.GetWindowDC(ctypes.c_void_p(hwnd))
    hdc_mem = gdi32.CreateCompatibleDC(hdc_window)
    bitmap = gdi32.CreateCompatibleBitmap(hdc_window, width, height)
    if not (hdc_window and hdc_mem and bitmap):
        result["warnings"].append("could not allocate a capture surface")
        return result
    previous = gdi32.SelectObject(hdc_mem, bitmap)
    try:
        painted = bool(user32.PrintWindow(ctypes.c_void_p(hwnd), hdc_mem, flags))
        info = _BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height  # top-down
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = 0  # BI_RGB
        stride = width * 4
        buffer = ctypes.create_string_buffer(stride * height)
        scanned = gdi32.GetDIBits(
            hdc_mem, bitmap, 0, height, buffer, ctypes.byref(info), 0
        )
        result["print_window_returned"] = painted
        if scanned:
            # Little-endian BGRA memory is exactly QImage.Format_RGB32.
            image = QImage(
                buffer.raw, width, height, stride, QImage.Format_RGB32
            ).copy()
            path.parent.mkdir(parents=True, exist_ok=True)
            saved = bool(image.save(str(path), "PNG"))
            summary = _image_summary(image)
            result.update(
                {
                    "ok": saved,
                    "bytes": path.stat().st_size if path.exists() else 0,
                    "image_size": summary["size"],
                    "unique_colours": summary["unique_colours"],
                    "blank_suspect": summary["blank_suspect"],
                }
            )
            if summary["blank_suspect"]:
                result["warnings"].append(
                    "PrintWindow returned a flat image; a GPU/DComp surface "
                    "may be uncapturable this way"
                )
        else:
            result["warnings"].append("GetDIBits failed")
    finally:
        gdi32.SelectObject(hdc_mem, previous)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(ctypes.c_void_p(hwnd), hdc_window)

    if not result["ok"]:
        result["warnings"].append("no pixels were captured")
    result["caveats"].append(
        "PrintWindow may omit hardware-composited or native video surfaces; "
        "a blank result is not proof the window is blank on screen"
    )
    return result


# --------------------------------------------------------------------------
# geometry inspection
# --------------------------------------------------------------------------

def _clip_rect_in_root(widget: QWidget, root: QWidget) -> QRect:
    """Intersection of the widget rect with every ancestor clip in root space.

    Scroll areas clip their viewport, which is what scrolled-out content must
    be measured against.  Widgets that are not inside the viewport (scroll
    bars, corner widgets) are clipped by the scroll area's own rect instead.
    """

    rect = QRect(widget.mapTo(root, QPoint(0, 0)), widget.size())
    node = widget.parentWidget()
    guard = 0
    while node is not None and guard < 100:
        if isinstance(node, QAbstractScrollArea):
            viewport = node.viewport()
            inside = viewport is not None and (
                widget is viewport or viewport.isAncestorOf(widget)
            )
            target = viewport if inside else node
            rect = rect.intersected(
                QRect(target.mapTo(root, QPoint(0, 0)), target.size())
            )
        else:
            rect = rect.intersected(
                QRect(node.mapTo(root, QPoint(0, 0)), node.size())
            )
        if node is root:
            break
        node = node.parentWidget()
        guard += 1
    return rect


def _scroll_ancestor(widget: QWidget, root: QWidget) -> str:
    node = widget.parentWidget()
    guard = 0
    while node is not None and guard < 100:
        if isinstance(node, QAbstractScrollArea):
            return _path(node, root)
        if node is root:
            break
        node = node.parentWidget()
        guard += 1
    return ""


_TEXT_CLASSES = (QLabel, QAbstractButton)


def _raw_text(widget: QWidget) -> str:
    if isinstance(widget, QLineEdit):
        return widget.displayText()
    if isinstance(widget, QAbstractSpinBox):
        return widget.text()
    if isinstance(widget, QComboBox):
        return widget.currentText()
    if isinstance(widget, (QLabel, QAbstractButton)):
        return widget.text()
    return ""


def _text_warnings(widget: QWidget, root: QWidget) -> list[dict]:
    """Flag only text that cannot fit its own content rect.

    Skipped on purpose: line edits, combo boxes and spin boxes (scroll or
    elide by design), multi-line text (height-driven), and word-wrapped
    labels (they wrap instead of truncating).  Ellipsis/elide is not
    detected, so a label that fits its rect but is elided by the style is
    not reported as a defect.
    """

    if not isinstance(widget, _TEXT_CLASSES):
        return []
    if isinstance(widget, (QLineEdit, QComboBox, QAbstractSpinBox)):
        return []
    if isinstance(widget, QLabel) and widget.textFormat() == Qt.RichText:
        return []  # markup would be measured as literal characters
    text = _raw_text(widget)
    if not text or text.lstrip().startswith("<"):
        return []
    if "\n" in text:
        return []
    if isinstance(widget, QLabel) and widget.wordWrap():
        return []
    if (
        isinstance(widget, QAbstractButton)
        and not widget.text().strip()
        and not widget.icon().isNull()
    ):
        return []  # icon-only button: text metrics are irrelevant
    metrics = QFontMetrics(widget.font())
    needed = metrics.horizontalAdvance(text)
    usable = widget.contentsRect().width()
    if needed <= usable + 1:
        return []
    return [
        {
            "severity": "warning",
            "kind": "text_overflow",
            "path": _path(widget, root),
            "message": f"{len(text)} chars need {needed}px but {usable}px is available",
            "text_preview": _preview_text(text),
        }
    ]


def inspect_widget(
    widget: QWidget,
    *,
    max_depth: int = 40,
    include_hidden: bool = True,
) -> dict[str, Any]:
    """Return logical geometry, clipping and text evidence for *widget*.

    *widget* is the root: every rectangle is mapped into its coordinate
    space and reported in device-independent pixels.  Physical values are
    added per node via ``device_pixel_ratio``.
    """

    ensure_app()
    root = widget
    root_origin = root.mapTo(root.window(), QPoint(0, 0))
    tab_positions = {
        id(item): index for index, item in enumerate(_tab_chain(root))
    }
    nodes: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    dpr = _dpr(root)

    def visit(node: QWidget, depth: int) -> None:
        if depth > max_depth:
            return
        visible = _is_shown(node, root)
        if not visible and not include_hidden:
            return
        rect_root = QRect(node.mapTo(root, QPoint(0, 0)), node.size())
        effective = _clip_rect_in_root(node, root) if visible else QRect()
        entry: dict[str, Any] = {
            "path": _path(node, root),
            "class": node.__class__.__name__,
            "object_name": node.objectName(),
            "depth": depth,
            "visible": visible,
            "enabled": node.isEnabled(),
            "geometry_logical": _rect(rect_root),
            "geometry_device": _rect_px(rect_root, dpr),
            "size": [node.width(), node.height()],
            "minimum_size": [node.minimumWidth(), node.minimumHeight()],
            "size_hint": [node.sizeHint().width(), node.sizeHint().height()],
            "effective_visible_rect": _rect(effective),
            "fully_clipped": visible and effective.isEmpty(),
            "focus_policy": node.focusPolicy().name,
            "tab_position": tab_positions.get(id(node)),
        }
        if not visible:
            entry["intentional_offscreen"] = _hidden_reason(node, root)
        else:
            scroll_parent = _scroll_ancestor(node, root)
            if scroll_parent:
                entry["inside_scroll_area"] = scroll_parent
                if effective != rect_root:
                    entry["scroll_clipped"] = True
                    entry["effective_visible_rect"] = _rect(effective)
        text = _widget_text(node)
        if text:
            entry["text_preview"] = text
        nodes.append(entry)

        if visible:
            internal = node.objectName().startswith(
                "qt_"
            ) or node.__class__.__name__ in {"QScrollBar", "QAbstractScrollBar"}
            scroll_clipped = bool(entry.get("scroll_clipped"))
            if effective.isEmpty() and not internal and node is not root:
                if scroll_clipped:
                    warnings.append(
                        {
                            "severity": "info",
                            "kind": "scrolled_out_of_view",
                            "path": entry["path"],
                            "message": (
                                "outside the scroll viewport; reachable by "
                                "scrolling, not a layout defect"
                            ),
                        }
                    )
                else:
                    warnings.append(
                        {
                            "severity": "warning",
                            "kind": "fully_clipped",
                            "path": entry["path"],
                            "message": "visible widget has no effective on-screen area",
                        }
                    )
            texts = _text_warnings(node, root)
            warnings.extend(texts)
            explicitly_sized = (
                node.minimumWidth() == node.maximumWidth()
                and node.minimumHeight() == node.maximumHeight()
            )
            adjustable = node.__class__.__name__ not in {"QToolButton", "QScrollBar"}
            if (
                not texts
                and not internal
                and not effective.isEmpty()
                and not explicitly_sized
                and adjustable
            ):
                hint = node.minimumSizeHint()
                # 1px slack: styles round hints and metrics independently.
                if (
                    node.width() < hint.width() - 1
                    or node.height() < hint.height() - 1
                ):
                    warnings.append(
                        {
                            "severity": "warning",
                            "kind": "below_minimum_size",
                            "path": entry["path"],
                            "message": (
                                f"size {node.width()}x{node.height()} is below "
                                f"minimumSizeHint {hint.width()}x{hint.height()}"
                            ),
                        }
                    )
            if not entry.get("inside_scroll_area"):
                parent = node.parentWidget()
                if parent is not None and parent is not root:
                    parent_rect = QRect(
                        parent.mapTo(root, QPoint(0, 0)), parent.size()
                    )
                    if not parent_rect.contains(rect_root) and not isinstance(
                        parent, QAbstractScrollArea
                    ):
                        warnings.append(
                            {
                                "severity": "info",
                                "kind": "extends_past_parent",
                                "path": entry["path"],
                                "message": "widget rect exceeds its non-scroll parent",
                            }
                        )

        for child in node.findChildren(
            QWidget, options=Qt.FindDirectChildrenOnly
        ):
            visit(child, depth + 1)

    visit(root, 0)

    return {
        "root": _path(root),
        "platform": _platform_name(),
        "offscreen_platform": _is_offscreen_platform(),
        "device_pixel_ratio": dpr,
        "root_origin_in_window": [root_origin.x(), root_origin.y()],
        "root_rect_logical": _rect(QRect(QPoint(0, 0), root.size())),
        "screen": _screen_info(root),
        "widget_count": len(nodes),
        "nodes": nodes,
        "warnings": warnings,
        "caveats": [
            "rectangles are Qt logical pixels relative to the inspected root",
            "visible means 'visible to root', not 'unobstructed on screen'",
            "geometry_device is logical * DPR rounded per rect, an estimate",
        ],
    }


# --------------------------------------------------------------------------
# focus order
# --------------------------------------------------------------------------

def _tab_chain(root: QWidget) -> list[QWidget]:
    """Qt's declared focus chain, restricted to *root*'s subtree.

    Qt skips hidden widgets during traversal, so they are skipped here too.
    """

    window = root.window()
    chain: list[QWidget] = []
    node = window.nextInFocusChain()
    guard = 0
    limit = 2000
    while node is not None and guard < limit:
        if node is window:
            break
        if (
            (node is root or root.isAncestorOf(node))
            and node.focusPolicy() & Qt.TabFocus
            and _is_shown(node, root)
        ):
            chain.append(node)
        node = node.nextInFocusChain()
        guard += 1
    return chain


def _focus_entry(widget: QWidget, root: QWidget) -> dict[str, Any]:
    return {
        "path": _path(widget, root),
        "class": widget.__class__.__name__,
        "object_name": widget.objectName(),
        "focus_policy": widget.focusPolicy().name,
        "enabled": widget.isEnabled(),
        "visible": _is_shown(widget, root),
        "text_preview": _widget_text(widget),
    }


def inspect_focus_order(
    widget: QWidget,
    *,
    route_keys: bool = True,
    max_tabs: int | None = None,
) -> dict[str, Any]:
    """Report the tab chain and, optionally, real Qt Tab routing.

    Key routing uses ``QTest.keyClick`` so the platform input pipeline maps
    the key and Qt's own ``focusNextPrevChild`` runs.  It proves the widget's
    key handling, not that the OS delivered a physical Tab key press.  The
    traversal always restores the widget that had focus on entry.
    """

    ensure_app()
    app = QApplication.instance()
    root = widget
    window = root.window()
    chain = _tab_chain(root)
    warnings: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "root": _path(root),
        "platform": _platform_name(),
        "offscreen_platform": _is_offscreen_platform(),
        "chain": [_focus_entry(item, root) for item in chain],
        "chain_length": len(chain),
        "routed": False,
        "steps": [],
        "matches_chain": None,
        "warnings": warnings,
        "caveats": [
            "QTest.keyClick exercises Qt key handling, not an OS-delivered key",
            "an unfocused window may not route focus changes at all",
        ],
    }
    if not chain:
        warnings.append("no widgets accept tab focus")
        return result
    if not root.isVisible():
        warnings.append("root is not shown; tab routing skipped")
        return result
    if not route_keys or app is None:
        return result

    original = app.focusWidget()
    _pump(0)
    start = app.focusWidget()
    result["focus_was_inside_root"] = bool(
        start is not None and (root is start or root.isAncestorOf(start))
    )
    result["window_active"] = window.isActiveWindow()
    if not result["focus_was_inside_root"]:
        start = chain[0]
        start.setFocus(Qt.TabFocusReason)
        _pump(0)

    limit = max_tabs if max_tabs is not None else len(chain) + 1
    steps: list[dict[str, Any]] = []
    try:
        for _ in range(limit):
            current = app.focusWidget() or start
            steps.append(_focus_entry(current, root))
            QTest.keyClick(current, Qt.Key_Tab)
            _pump(0)
            if app.focusWidget() is current:
                steps[-1]["routing_stalled"] = True
                break
        # One reverse step from the current position proves Shift+Tab routing.
        current = app.focusWidget()
        if current is not None and not steps[-1].get("routing_stalled"):
            QTest.keyClick(current, Qt.Key_Tab, Qt.ShiftModifier)
            _pump(0)
            back = app.focusWidget()
            result["reverse_from"] = _path(current, root)
            result["reverse_to"] = _path(back, root) if back is not None else ""
            result["reverse_moved"] = back is not None and back is not current
    finally:
        if original is not None:
            original.setFocus(Qt.OtherFocusReason)
            _pump(0)

    seen = [step["path"] for step in steps]
    expected = [_path(item, root) for item in chain]
    result["steps"] = steps
    result["routed"] = True
    result["matches_chain"] = all(
        path == expected[index % len(expected)] for index, path in enumerate(seen)
    )
    result["wrapped"] = len(seen) > len(expected) and seen[-1] == expected[0]
    if not result["matches_chain"]:
        warnings.append("observed tab order differs from the declared focus chain")
    if any(step.get("routing_stalled") for step in steps):
        warnings.append("focus did not move after a Tab; window may be inactive")
    if len(seen) < len(expected):
        warnings.append("tab traversal stopped before reaching every focusable widget")
    if result.get("reverse_moved") is False:
        warnings.append("Shift+Tab did not move focus")
    return result


# --------------------------------------------------------------------------
# CLI for disposable fixtures
# --------------------------------------------------------------------------

def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    return repr(value)


def main(argv: Iterable[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--fixture",
        type=Path,
        help="Python file defining build_widget() -> QWidget",
    )
    parser.add_argument("--out", type=Path, default=Path("qt-ui-probe-out"))
    parser.add_argument("--no-focus", action="store_true")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.fixture is None:
        parser.error("--fixture is required")

    import importlib.util

    spec = importlib.util.spec_from_file_location("_probe_fixture", args.fixture)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    build: Callable[[], QWidget] = module.build_widget

    app = ensure_app()
    widget = build()
    widget.show()
    _pump(50)

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    report = {
        "capture": capture_widget(widget, out / "widget.png", wait_ms=50),
        "inspect": inspect_widget(widget),
        "focus": inspect_focus_order(widget, route_keys=not args.no_focus),
    }
    if args.native:
        report["native"] = capture_native_window(widget, out / "window.png")
    (out / "report.json").write_text(
        json.dumps(report, indent=2, default=_json_default), encoding="utf-8"
    )
    summary = {
        "out": str(out),
        "warnings": report["inspect"]["warnings"],
    }
    print(json.dumps(summary, indent=2))
    widget.close()
    app.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
