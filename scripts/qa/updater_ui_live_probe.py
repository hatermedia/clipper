#!/usr/bin/env python3
"""Hosted live evidence for the Clipper updater card.

This is QA-only. It never installs, activates, signs or builds anything. It
creates a real CardWindow on the current Windows desktop, asks the shipped
layout/paint code to render each terminal/working state, captures the live
client area, and holds a card open for the UI Automation probe.

The capture path deliberately tries two independent Win32 methods and records
both outcomes:

* PrintWindow(PW_RENDERFULLCONTENT) — survives occlusion, usually includes the
  child buttons on a composed desktop;
* screen BitBlt of the client rectangle — the literal pixels a user sees, but
  black if the hosted session is locked or has no composing desktop.

A black result is never uploaded as proof: if both methods produce fewer than
MIN_UNIQUE_COLORS distinct colours, the probe fails and writes the diagnostic
report instead.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import os
import platform
import sys
import time
import traceback
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path

if os.name != "nt":
    raise SystemExit("updater_ui_live_probe.py requires Windows")

from clipper import __version__ as clipper_version  # noqa: E402
from clipper import updater_ui as ui  # noqa: E402

if not getattr(ui, "_IS_WINDOWS", False):
    raise SystemExit("clipper.updater_ui did not initialise its Windows bindings")

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SW_SHOW = 5
SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
PW_RENDERFULLCONTENT = 0x00000002
RDW_INVALIDATE = 0x0001
RDW_UPDATENOW = 0x0100
RDW_ALLCHILDREN = 0x0080
RDW_FRAME = 0x0400
SM_CXSCREEN = 0
SM_CYSCREEN = 1
LOGPIXELSX = 88
WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_MOUSEMOVE = 0x0200
WM_QUIT = 0x0012
VK_TAB = 0x09
PM_REMOVE = 0x0001
DESKTOP_READOBJECTS = 0x0001
UOI_NAME = 2
MIN_UNIQUE_COLORS = 32


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


def _proto(func, restype, *argtypes):
    func.restype = restype
    func.argtypes = list(argtypes)
    return func


_get_dc = _proto(user32.GetDC, wintypes.HDC, wintypes.HWND)
_release_dc = _proto(user32.ReleaseDC, ctypes.c_int, wintypes.HWND, wintypes.HDC)
_get_client_rect = _proto(
    user32.GetClientRect, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT)
)
_client_to_screen = _proto(
    user32.ClientToScreen, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.POINT)
)
_get_window_rect = _proto(
    user32.GetWindowRect, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT)
)
_set_window_pos = _proto(
    user32.SetWindowPos,
    wintypes.BOOL,
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
)
_show_window = _proto(user32.ShowWindow, wintypes.BOOL, wintypes.HWND, ctypes.c_int)
_set_foreground = _proto(user32.SetForegroundWindow, wintypes.BOOL, wintypes.HWND)
_bring_to_top = _proto(user32.BringWindowToTop, wintypes.BOOL, wintypes.HWND)
_update_window = _proto(user32.UpdateWindow, wintypes.BOOL, wintypes.HWND)
_redraw_window = _proto(
    user32.RedrawWindow,
    wintypes.BOOL,
    wintypes.HWND,
    ctypes.POINTER(wintypes.RECT),
    wintypes.HANDLE,
    wintypes.UINT,
)
_is_window = _proto(user32.IsWindow, wintypes.BOOL, wintypes.HWND)
_is_window_visible = _proto(user32.IsWindowVisible, wintypes.BOOL, wintypes.HWND)
_get_focus = _proto(user32.GetFocus, wintypes.HWND)
_set_focus = _proto(user32.SetFocus, wintypes.HWND, wintypes.HWND)
_get_cursor_pos = _proto(
    user32.GetCursorPos, wintypes.BOOL, ctypes.POINTER(wintypes.POINT)
)
_set_cursor_pos = _proto(user32.SetCursorPos, wintypes.BOOL, ctypes.c_int, ctypes.c_int)
_get_foreground = _proto(user32.GetForegroundWindow, wintypes.HWND)
_get_window_text = _proto(
    user32.GetWindowTextW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int
)
_get_class_name = _proto(
    user32.GetClassNameW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int
)
_get_parent = _proto(user32.GetParent, wintypes.HWND, wintypes.HWND)
_is_window_enabled = _proto(user32.IsWindowEnabled, wintypes.BOOL, wintypes.HWND)
_get_window_long_ptr = _proto(
    user32.GetWindowLongPtrW, ctypes.c_ssize_t, wintypes.HWND, ctypes.c_int
)
_get_dlg_ctrl_id = _proto(user32.GetDlgCtrlID, ctypes.c_int, wintypes.HWND)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_enum_child_windows = _proto(
    user32.EnumChildWindows, wintypes.BOOL, wintypes.HWND, WNDENUMPROC, wintypes.LPARAM
)
_send_message = _proto(
    user32.SendMessageW,
    LRESULT,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)
_post_message = _proto(
    user32.PostMessageW,
    wintypes.BOOL,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)
_peek_message = _proto(
    user32.PeekMessageW,
    wintypes.BOOL,
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
)
_is_dialog_message = _proto(
    user32.IsDialogMessageW,
    wintypes.BOOL,
    wintypes.HWND,
    ctypes.POINTER(wintypes.MSG),
)
_translate_message = _proto(
    user32.TranslateMessage, wintypes.BOOL, ctypes.POINTER(wintypes.MSG)
)
_dispatch_message = _proto(
    user32.DispatchMessageW, LRESULT, ctypes.POINTER(wintypes.MSG)
)
_get_system_metrics = _proto(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_get_dpi_for_window = _proto(user32.GetDpiForWindow, ctypes.c_uint, wintypes.HWND)
_print_window = _proto(user32.PrintWindow, wintypes.BOOL, wintypes.HWND, wintypes.HDC, wintypes.UINT)
_get_window_thread_process_id = _proto(
    user32.GetWindowThreadProcessId,
    wintypes.DWORD,
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
)
_open_input_desktop = _proto(
    user32.OpenInputDesktop,
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.BOOL,
    wintypes.DWORD,
)
_close_desktop = _proto(user32.CloseDesktop, wintypes.BOOL, wintypes.HANDLE)

# MSAA/UIA providers are published through WM_GETOBJECT, and a standard control's
# class proc marshals its IAccessible with LresultFromObject. Recording the
# owning thread's COM apartment is diagnostic: it tells a reader whether a
# missing Button/Text element is a provider layer the shipped thread never
# initialised, rather than a probe-side traversal mistake.
_ole32 = ctypes.WinDLL("ole32", use_last_error=True)
_co_get_apartment_type = _proto(
    _ole32.CoGetApartmentType,
    ctypes.c_long,
    ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_int),
)
_get_user_object_information = _proto(
    user32.GetUserObjectInformationW,
    wintypes.BOOL,
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPWSTR,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
)

_create_compatible_dc = _proto(
    gdi32.CreateCompatibleDC, wintypes.HDC, wintypes.HDC
)
_delete_dc = _proto(gdi32.DeleteDC, wintypes.BOOL, wintypes.HDC)
_create_dib_section = _proto(
    gdi32.CreateDIBSection,
    wintypes.HBITMAP,
    wintypes.HDC,
    ctypes.POINTER(BITMAPINFO),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
)
_select_object = _proto(
    gdi32.SelectObject, wintypes.HGDIOBJ, wintypes.HDC, wintypes.HGDIOBJ
)
_delete_object = _proto(gdi32.DeleteObject, wintypes.BOOL, wintypes.HGDIOBJ)
_bit_blt = _proto(
    gdi32.BitBlt,
    wintypes.BOOL,
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.DWORD,
)
_get_device_caps = _proto(
    gdi32.GetDeviceCaps, ctypes.c_int, wintypes.HDC, ctypes.c_int
)

_get_current_process_id = _proto(kernel32.GetCurrentProcessId, wintypes.DWORD)
_get_console_window = _proto(kernel32.GetConsoleWindow, wintypes.HWND)
_destroy_window = _proto(user32.DestroyWindow, wintypes.BOOL, wintypes.HWND)
_process_id_to_session = _proto(
    kernel32.ProcessIdToSessionId,
    wintypes.BOOL,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
)
_wts_get_active_console_session_id = _proto(
    kernel32.WTSGetActiveConsoleSessionId, wintypes.DWORD
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _window_text(hwnd) -> str:
    if not hwnd:
        return ""
    buffer = ctypes.create_unicode_buffer(512)
    _get_window_text(hwnd, buffer, len(buffer))
    return buffer.value


def _class_name(hwnd) -> str:
    if not hwnd:
        return ""
    buffer = ctypes.create_unicode_buffer(128)
    _get_class_name(hwnd, buffer, len(buffer))
    return buffer.value


def _client_screen_rect(hwnd) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    point = wintypes.POINT(0, 0)
    if not _get_client_rect(hwnd, ctypes.byref(rect)):
        raise OSError(ctypes.get_last_error(), "GetClientRect failed")
    if not _client_to_screen(hwnd, ctypes.byref(point)):
        raise OSError(ctypes.get_last_error(), "ClientToScreen failed")
    return point.x, point.y, rect.right - rect.left, rect.bottom - rect.top


def _window_rect(hwnd) -> list[int]:
    rect = wintypes.RECT()
    _get_window_rect(hwnd, ctypes.byref(rect))
    return [rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top]


@contextlib.contextmanager
def _surface(width: int, height: int):
    screen = _get_dc(None)
    if not screen:
        raise OSError(ctypes.get_last_error(), "GetDC(NULL) failed")
    memory = _create_compatible_dc(screen)
    if not memory:
        _release_dc(None, screen)
        raise OSError(ctypes.get_last_error(), "CreateCompatibleDC failed")

    info = BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    info.bmiHeader.biWidth = width
    info.bmiHeader.biHeight = -height
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = 0
    bits = ctypes.c_void_p()
    bitmap = _create_dib_section(
        memory, ctypes.byref(info), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
    )
    if not bitmap or not bits:
        _delete_dc(memory)
        _release_dc(None, screen)
        raise OSError(ctypes.get_last_error(), "CreateDIBSection failed")

    old = _select_object(memory, bitmap)
    try:
        yield memory, bits, screen
    finally:
        _select_object(memory, old)
        _delete_object(bitmap)
        _delete_dc(memory)
        _release_dc(None, screen)


def _unique_colors(buffer: bytes) -> int:
    return len(
        {
            buffer[index] | (buffer[index + 1] << 8) | (buffer[index + 2] << 16)
            for index in range(0, len(buffer), 4)
        }
    )


def _to_rgba(buffer: bytes) -> bytes:
    rgba = bytearray(len(buffer))
    for index in range(0, len(buffer), 4):
        rgba[index] = buffer[index + 2]
        rgba[index + 1] = buffer[index + 1]
        rgba[index + 2] = buffer[index]
        rgba[index + 3] = 255
    return bytes(rgba)


def _redraw(hwnd) -> None:
    _redraw_window(
        hwnd,
        None,
        None,
        RDW_INVALIDATE | RDW_UPDATENOW | RDW_ALLCHILDREN | RDW_FRAME,
    )
    _update_window(hwnd)


def _pump(window, seconds: float) -> None:
    message = wintypes.MSG()
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        while _peek_message(
            ctypes.byref(message), None, 0, 0, PM_REMOVE
        ):
            if message.message == WM_QUIT:
                return
            if not _is_dialog_message(window.hwnd, ctypes.byref(message)):
                _translate_message(ctypes.byref(message))
                _dispatch_message(ctypes.byref(message))
        time.sleep(0.01)


def _set_state(window, state, scale: float) -> None:
    window.view = state
    window.scale = float(scale)
    width, height = ui.card_size(scale)
    screen_width = _get_system_metrics(SM_CXSCREEN)
    screen_height = _get_system_metrics(SM_CYSCREEN)
    x = max(0, (screen_width - width) // 2)
    y = max(0, (screen_height - height) // 2)
    _set_window_pos(
        window.hwnd,
        HWND_TOPMOST,
        x,
        y,
        width,
        height,
        SWP_SHOWWINDOW | SWP_NOACTIVATE,
    )
    _bring_to_top(window.hwnd)
    _set_foreground(window.hwnd)
    if hasattr(window, "_apply_region"):
        window._apply_region()
    # The candidate may draw text directly or expose it through native STATIC
    # children. Call whichever hooks exist; the harness must not depend on one
    # implementation detail while the UI worker is still finishing.
    for name in ("_apply_fonts", "_place_statics", "_place_controls"):
        hook = getattr(window, name, None)
        if callable(hook):
            hook()
    sync_text = getattr(window, "_sync_text", None)
    if callable(sync_text):
        try:
            sync_text(announce=False)
        except TypeError:
            try:
                sync_text(False)
            except TypeError:
                sync_text()
    sync = getattr(window, "_sync_controls", None) or getattr(window, "_sync_buttons", None)
    if callable(sync):
        sync()
    _redraw(window.hwnd)
    _pump(window, 0.20)


def _grab(hwnd, method: str) -> tuple[int, int, bytes]:
    x, y, width, height = _client_screen_rect(hwnd)
    with _surface(width, height) as (memory, bits, screen):
        # CreateDIBSection does not promise zeroed pixels. A PrintWindow that
        # returns TRUE without painting must not look like a colourful capture.
        ctypes.memset(bits.value, 0, width * height * 4)
        if method == "print":
            ok = _print_window(hwnd, memory, PW_RENDERFULLCONTENT)
            if not ok:
                ok = _print_window(hwnd, memory, 0)
            if not ok:
                raise OSError(ctypes.get_last_error(), "PrintWindow failed")
        elif method == "screen":
            ok = _bit_blt(
                memory, 0, 0, width, height, screen, x, y, SRCCOPY | CAPTUREBLT
            )
            if not ok:
                raise OSError(ctypes.get_last_error(), "BitBlt failed")
        else:
            raise ValueError(method)
        buffer = ctypes.string_at(bits, width * height * 4)
    return width, height, buffer


def _capture_best(hwnd, path: Path) -> dict:
    attempts: list[dict] = []
    best: tuple[int, str, bytes, int, int] | None = None
    # Screen-first is deliberate: BitBlt of the client area includes the child
    # BUTTON windows exactly as the user sees them. PrintWindow is the fallback
    # for a locked/occluded session, but a custom window can return TRUE while
    # omitting its owner-draw children.
    for method in ("screen", "print"):
        try:
            width, height, buffer = _grab(hwnd, method)
            unique = _unique_colors(buffer)
            rgba = _to_rgba(buffer)
            digest = _sha256_bytes(rgba)
            attempts.append(
                {
                    "method": method,
                    "unique_colors": unique,
                    "sha256": digest,
                    "width": width,
                    "height": height,
                }
            )
            if best is None or unique > best[0]:
                best = (unique, method, rgba, width, height)
            if unique >= MIN_UNIQUE_COLORS:
                break
        except Exception as exc:  # noqa: BLE001 - recorded as evidence
            attempts.append(
                {"method": method, "error": f"{type(exc).__name__}: {exc}"}
            )

    if best is None or best[0] < MIN_UNIQUE_COLORS:
        raise RuntimeError(
            "live capture produced a blank/flat image; "
            f"attempts={json.dumps(attempts, ensure_ascii=False)}"
        )

    unique, method, rgba, width, height = best
    ui._write_png(path, width, height, rgba)
    return {
        "method": method,
        "unique_colors": unique,
        "attempts": attempts,
        "width": width,
        "height": height,
        "path": path.name,
        "sha256": _sha256_file(path),
    }


def _child_controls(window) -> list[dict]:
    """Enumerate native children without assuming the window's private dicts."""

    items: list[dict] = []

    @WNDENUMPROC
    def callback(hwnd, _lparam):
        parent = int(_get_parent(hwnd) or 0)
        items.append(
            {
                "hwnd": int(hwnd),
                "parent": parent,
                "id": int(_get_dlg_ctrl_id(hwnd)),
                "class_name": _class_name(hwnd),
                "label": _window_text(hwnd),
                "visible": bool(_is_window_visible(hwnd)),
                "enabled": bool(_is_window_enabled(hwnd)),
                "style": int(_get_window_long_ptr(hwnd, -16)),
                "rect": _window_rect(hwnd),
            }
        )
        return True

    _enum_child_windows(window.hwnd, callback, 0)
    return items


def _button_snapshot(window) -> list[dict]:
    return [
        item
        for item in _child_controls(window)
        if item["class_name"].upper() == "BUTTON" and item["visible"]
    ]


def _focus_snapshot(window) -> dict:
    focus = _get_focus()
    buttons = _button_snapshot(window)
    primary_id = getattr(ui, "ID_PRIMARY", 101)
    primary = next(
        (item["hwnd"] for item in buttons if item["id"] == primary_id),
        buttons[0]["hwnd"] if buttons else 0,
    )
    return {
        "hwnd": int(focus or 0),
        "label": _window_text(focus),
        "is_primary": bool(focus and primary and int(focus) == primary),
    }


def _physical_hover(window, hwnd) -> dict:
    """Move the real cursor onto the control and report what the control saw.

    A posted ``WM_MOUSEMOVE`` is not enough: the subclass registers
    ``TME_LEAVE``, and the next idle with the real cursor outside the window
    clears the state again. Moving the actual cursor is what a user does, so
    the evidence matches the shipped hover path.
    """

    record = {
        "attempted": True,
        "set_cursor": False,
        "hover": False,
        "subclassed": False,
        "screen": None,
        "previous": None,
        "error": None,
    }
    try:
        state = getattr(ui, "_BUTTON_STATE", {}).get(int(hwnd), {})
        record["subclassed"] = bool(state.get("old"))
        left, top, width, height = _window_rect(hwnd)
        target_x = left + max(1, width // 2)
        target_y = top + max(1, height // 2)
        point = wintypes.POINT()
        if _get_cursor_pos(ctypes.byref(point)):
            record["previous"] = [int(point.x), int(point.y)]
            # Move away first so the follow-up move is a real position change.
            _set_cursor_pos(0, 0)
            _pump(window, 0.05)
        record["screen"] = [target_x, target_y]
        record["set_cursor"] = bool(_set_cursor_pos(target_x, target_y))
        _pump(window, 0.35)
        record["hover"] = bool(
            getattr(ui, "_BUTTON_STATE", {}).get(int(hwnd), {}).get("hover")
        )
    except Exception as exc:  # noqa: BLE001
        record["error"] = f"{type(exc).__name__}: {exc}"
    return record


def _restore_cursor(window, record: dict) -> None:
    previous = record.get("previous")
    if not previous:
        return
    try:
        _set_cursor_pos(int(previous[0]), int(previous[1]))
        _pump(window, 0.05)
    except Exception:  # noqa: BLE001
        pass


# --- bounded positive control ------------------------------------------------ #
#
# The hosted UIA client has twice reported the card's four native children as
# provider-less ``Pane`` elements. That can be the card (product) or the hosted
# UIA/MSAA bridge (runner). A stock ``BUTTON``/``STATIC`` pair inside a stock
# dialog parent, and a second pair under a custom ``DefWindowProc`` parent, is
# the control: if the same UIA client types these as Button/Text while the card
# stays Pane, the gap is the card provider; if the stock pair is also Pane, the
# hosted UIA stack is the cause.
#
# The control lives in this same live process (and therefore the same session
# and desktop as the card), and it exists only for the hold window, so the
# comparison is exact and bounded. It is created after every capture so it can
# never appear in a card image, and it is WS_EX_NOACTIVATE so it cannot steal
# the card's focus.

_POSITIVE_CLASS = "ClipperQaPositiveControl"
_POSITIVE_PARENT_STYLE = 0x90000000  # WS_POPUP | WS_VISIBLE
_POSITIVE_PARENT_EXSTYLE = 0x08000000  # WS_EX_NOACTIVATE
_POSITIVE_BUTTON_STYLE = 0x50010000  # WS_CHILD|WS_VISIBLE|WS_TABSTOP|BS_PUSHBUTTON
_POSITIVE_STATIC_STYLE = 0x50000000  # WS_CHILD|WS_VISIBLE|SS_LEFT
_POSITIVE_BUTTON_TEXT = "QA control button"
_POSITIVE_STATIC_TEXT = "QA control text"
_positive_class_registered = False


@ui.WNDPROC
def _positive_parent_proc(hwnd, msg, wparam, lparam):
    """A custom parent that deliberately does not handle WM_GETOBJECT."""

    return ui.user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def _ensure_positive_class() -> bool:
    global _positive_class_registered
    if _positive_class_registered:
        return True
    wc = ui.WNDCLASSW()
    wc.lpfnWndProc = _positive_parent_proc
    wc.hInstance = ui.kernel32.GetModuleHandleW(None)
    wc.hbrBackground = ctypes.cast(6, wintypes.HBRUSH)  # COLOR_WINDOW + 1
    wc.lpszClassName = _POSITIVE_CLASS
    if not ui.user32.RegisterClassW(ctypes.byref(wc)):
        if ctypes.get_last_error() != 1410:  # ERROR_CLASS_ALREADY_EXISTS
            return False
    _positive_class_registered = True
    return True


def _create_positive_control() -> dict:
    """Create the two bounded stock-control pairs and record their HWNDs.

    Never raises: a control that cannot be created is reported as unavailable
    and must not stop the card evidence.
    """

    record = {"created": False, "entries": [], "error": None}
    try:
        instance = ui.kernel32.GetModuleHandleW(None)
        if not _ensure_positive_class():
            record["error"] = f"RegisterClassW failed: {ctypes.get_last_error()}"
            return record
        specs = (
            ("stock-dialog", "#32770", 0, 0),
            ("custom-default-parent", _POSITIVE_CLASS, 0, 140),
        )
        for kind, class_name, left, top in specs:
            entry = {
                "kind": kind,
                "parent_class": class_name,
                "parent": {},
                "button": {},
                "static": {},
                "error": None,
            }
            parent = ui.user32.CreateWindowExW(
                _POSITIVE_PARENT_EXSTYLE,
                class_name,
                f"Clip QA control ({kind})",
                _POSITIVE_PARENT_STYLE,
                left,
                top,
                280,
                120,
                None,
                None,
                instance,
                None,
            )
            if not parent:
                entry["error"] = (
                    f"parent CreateWindowExW failed: {ctypes.get_last_error()}"
                )
                record["entries"].append(entry)
                continue
            button = ui.user32.CreateWindowExW(
                0,
                "BUTTON",
                _POSITIVE_BUTTON_TEXT,
                _POSITIVE_BUTTON_STYLE,
                12,
                12,
                160,
                30,
                parent,
                201,
                instance,
                None,
            )
            static = ui.user32.CreateWindowExW(
                0,
                "STATIC",
                _POSITIVE_STATIC_TEXT,
                _POSITIVE_STATIC_STYLE,
                12,
                52,
                250,
                40,
                parent,
                202,
                instance,
                None,
            )
            entry["parent"] = {
                "hwnd": int(parent),
                "class_name": _class_name(parent),
                "text": _window_text(parent),
            }
            entry["button"] = {
                "hwnd": int(button or 0),
                "class_name": _class_name(button) if button else "",
                "text": _window_text(button) if button else "",
                "id": 201,
            }
            entry["static"] = {
                "hwnd": int(static or 0),
                "class_name": _class_name(static) if static else "",
                "text": _window_text(static) if static else "",
                "id": 202,
            }
            if not button or not static:
                entry["error"] = (
                    f"child CreateWindowExW failed: {ctypes.get_last_error()}"
                )
            record["entries"].append(entry)
        record["created"] = any(
            entry["parent"].get("hwnd")
            and entry["button"].get("hwnd")
            and entry["static"].get("hwnd")
            for entry in record["entries"]
        )
    except BaseException as exc:  # noqa: BLE001 - a control must never fail the probe
        record["error"] = f"{type(exc).__name__}: {exc}"
    return record


def _destroy_positive_control(record: dict) -> None:
    if not record:
        return
    for entry in record.get("entries", []):
        for key in ("static", "button", "parent"):
            hwnd = (entry.get(key) or {}).get("hwnd")
            if hwnd and _is_window(hwnd):
                try:
                    ui.user32.DestroyWindow(hwnd)
                except Exception:
                    pass


def _desktop_name() -> tuple[str, int | None]:
    handle = _open_input_desktop(0, False, DESKTOP_READOBJECTS)
    if not handle:
        return "", ctypes.get_last_error()
    try:
        needed = wintypes.DWORD(0)
        _get_user_object_information(handle, UOI_NAME, None, 0, ctypes.byref(needed))
        buffer = ctypes.create_unicode_buffer(max(2, needed.value // ctypes.sizeof(wintypes.WCHAR)))
        if _get_user_object_information(
            handle, UOI_NAME, buffer, ctypes.sizeof(buffer), ctypes.byref(needed)
        ):
            return buffer.value, None
        return "", ctypes.get_last_error()
    finally:
        _close_desktop(handle)


def _basic_window_probe() -> dict:
    """Prove the session can create any top-level window, independent of the card."""

    try:
        handle = user32.CreateWindowExW(
            0,
            "STATIC",
            "Clipper QA window probe",
            0x00CF0000,  # WS_OVERLAPPEDWINDOW
            0,
            0,
            120,
            80,
            None,
            None,
            None,
            None,
        )
        if handle:
            user32.DestroyWindow(handle)
            return {"ok": True, "last_error": 0}
        return {"ok": False, "last_error": ctypes.get_last_error()}
    except BaseException:
        return {"ok": False, "error": traceback.format_exc(), "last_error": ctypes.get_last_error()}


def _apartment_info() -> dict:
    """Report the calling thread's COM apartment without initialising it."""

    try:
        apartment = ctypes.c_int(-1)
        qualifier = ctypes.c_int(-1)
        result = int(_co_get_apartment_type(ctypes.byref(apartment), ctypes.byref(qualifier)))
        return {
            "hr": result,
            "com_initialized": result == 0,
            # -1 current, 0 STA, 1 MTA, 2 neutral/NA, 3 main STA
            "apartment_type": int(apartment.value),
            "qualifier": int(qualifier.value),
        }
    except BaseException as exc:  # noqa: BLE001 - diagnostics must not fail the probe
        return {"hr": None, "com_initialized": None, "error": repr(exc)}


def _environment() -> dict:
    session = wintypes.DWORD(0)
    _process_id_to_session(_get_current_process_id(), ctypes.byref(session))
    screen = _get_dc(None)
    dpi = _get_device_caps(screen, LOGPIXELSX) if screen else 0
    if screen:
        _release_dc(None, screen)
    desktop, desktop_error = _desktop_name()
    return {
        "generated_at": _now(),
        "runner_environment": os.environ.get("RUNNER_ENVIRONMENT", ""),
        "github_run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", ""),
        "github_repository": os.environ.get("GITHUB_REPOSITORY", ""),
        "python": sys.version,
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "cwd": os.getcwd(),
        "clipper_version": clipper_version,
        "module": str(Path(ui.__file__).resolve()),
        "module_sha256": _sha256_file(Path(ui.__file__).resolve()),
        "process_id": int(_get_current_process_id()),
        "session_id": int(session.value),
        "active_console_session": int(_wts_get_active_console_session_id()),
        "thread_apartment": _apartment_info(),
        "input_desktop": desktop,
        "input_desktop_error": desktop_error,
        "screen": [
            _get_system_metrics(SM_CXSCREEN),
            _get_system_metrics(SM_CYSCREEN),
        ],
        "monitor_dpi": dpi,
        "foreground_window": int(_get_foreground() or 0),
        "console_window": int(_get_console_window() or 0),
    }


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    temporary.replace(path)


def _parse_scales(value: str) -> list[float]:
    scales = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        scale = float(part)
        if scale <= 0:
            raise argparse.ArgumentTypeError("scales must be positive")
        scales.append(scale)
    if not scales:
        raise argparse.ArgumentTypeError("at least one scale is required")
    return scales


def _hold(held, scenarios: dict, version: str, marker: Path, stop: Path, seconds: float) -> dict:
    state = scenarios["failure-safe"]
    _set_state(held, state, 1.0)
    buttons = _button_snapshot(held)
    positive = _create_positive_control()
    marker_payload = {
        "pid": os.getpid(),
        "hwnd": int(held.hwnd),
        "title": _window_text(held.hwnd),
        "state": "failure-safe",
        "version": version,
        "scale": float(held.scale),
        "monitor_dpi": int(_get_dpi_for_window(held.hwnd) or 0),
        "screen": [
            _get_system_metrics(SM_CXSCREEN),
            _get_system_metrics(SM_CYSCREEN),
        ],
        "buttons": buttons,
        "focus": _focus_snapshot(held),
        "thread_apartment": _apartment_info(),
        "expected_text": {
            "headline": ui.headline_text(state),
            "status": ui.status_text(state),
        },
        "native_text_controls": [
            item
            for item in _child_controls(held)
            if item["class_name"].upper() == "STATIC" and item["visible"]
        ],
        "positive_control": positive,
    }
    _write_json(marker, marker_payload)
    if stop.exists():
        stop.unlink()
    deadline = time.monotonic() + max(1.0, seconds)
    try:
        while not stop.exists() and time.monotonic() < deadline:
            _pump(held, 0.10)
    finally:
        _destroy_positive_control(positive)
    return {
        "marker": str(marker),
        "stop_seen": stop.exists(),
        "timed_out": not stop.exists(),
        "marker_payload": marker_payload,
    }


def _create_with_diagnostics(window) -> tuple[bool, list[dict]]:
    """Call CardWindow.create() while recording the exact failing Win32 step.

    The product intentionally swallows display errors and returns False so a
    missing card never blocks an update. For hosted evidence we need the reason,
    so wrap the public calls and private lifecycle methods without editing the
    product module.
    """

    events: list[dict] = []
    method_names = ("_place", "_apply_region", "_create_controls")
    user_calls = (
        (user32, "RegisterClassW"),
        (user32, "CreateWindowExW"),
        (user32, "LoadCursorW"),
        (user32, "ShowWindow"),
        (user32, "SetForegroundWindow"),
        (user32, "SetWindowLongPtrW"),
        (user32, "SendMessageW"),
        (user32, "SetWindowTextW"),
        (user32, "SetWindowPos"),
        (gdi32, "CreateRoundRectRgn"),
        (gdi32, "CreateSolidBrush"),
        (gdi32, "CreateFontW"),
        (gdi32, "AddFontResourceExW"),
    )
    original_methods = {}
    original_calls = []

    for name in method_names:
        original = getattr(ui.CardWindow, name, None)
        if not callable(original):
            continue
        original_methods[name] = original

        def wrapper(self, *args, _original=original, _name=name, **kwargs):
            try:
                return _original(self, *args, **kwargs)
            except BaseException:
                events.append({"step": _name, "error": traceback.format_exc()})
                raise

        setattr(ui.CardWindow, name, wrapper)
    for module, name in user_calls:
        original = getattr(module, name, None)
        if original is None:
            continue
        original_calls.append((module, name, original))

        def wrapper(*args, _original=original, _module=module, _name=name, **kwargs):
            try:
                result = _original(*args, **kwargs)
                events.append(
                    {
                        "call": _name,
                        "result": result if isinstance(result, (int, bool, type(None))) else repr(result),
                        "last_error": ctypes.get_last_error(),
                    }
                )
                return result
            except BaseException:
                events.append({"call": _name, "error": traceback.format_exc()})
                raise

        setattr(module, name, wrapper)

    try:
        ok = window.create()
        return bool(ok), events
    finally:
        for name, original in original_methods.items():
            setattr(ui.CardWindow, name, original)
        for module, name, original in original_calls:
            setattr(module, name, original)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="evidence directory")
    parser.add_argument("--scales", type=_parse_scales, default=[1.0, 1.5])
    parser.add_argument("--version", default="0.9.13")
    parser.add_argument("--hold-marker", default="")
    parser.add_argument("--hold-stop", default="")
    parser.add_argument("--hold-seconds", type=float, default=90.0)
    args = parser.parse_args(argv)

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report_path = out / "capture-report.json"
    report: dict = {
        "status": "starting",
        "generated_at": _now(),
        "version": args.version,
        "scales": list(args.scales),
        "environment": {},
        "captures": [],
        "checks": {},
        "hold": None,
        "create_diagnostics": [],
        "error": None,
    }

    try:
        report["environment"] = _environment()
        scenarios = ui.capture_scenarios(args.version)
        report["basic_window_probe"] = _basic_window_probe()
        window = ui.CardWindow(version=args.version)
        created, create_events = _create_with_diagnostics(window)
        report["create_diagnostics"] = create_events
        if not created:
            raise RuntimeError(
                "CardWindow.create() returned False; the hosted session has no usable desktop/window. "
                f"Diagnostics: {json.dumps(create_events, ensure_ascii=False)}"
            )
        try:
            for scale in report["scales"]:
                percent = int(round(scale * 100))
                for name, state in scenarios.items():
                    _set_state(window, state, scale)
                    path = out / f"live-{name}@{percent}.png"
                    captured = _capture_best(window.hwnd, path)
                    captured.update(
                        {
                            "state": name,
                            "scale": scale,
                            "expected_size": list(ui.card_size(scale)),
                            "client_rect": list(_client_screen_rect(window.hwnd)),
                            "window_rect": _window_rect(window.hwnd),
                            "window_visible": bool(_is_window_visible(window.hwnd)),
                            "monitor_dpi": int(_get_dpi_for_window(window.hwnd) or 0),
                            "buttons": _button_snapshot(window),
                        }
                    )
                    report["captures"].append(captured)
                    print(f"captured {path.name} via {captured['method']} ({captured['unique_colors']} colours)")

            safe = scenarios["failure-safe"]
            report["checks"]["focus_by_scale"] = {}
            focus_primary = 0
            for scale in report["scales"]:
                percent = int(round(scale * 100))
                _set_state(window, safe, scale)
                visible_buttons = _button_snapshot(window)
                focus_primary = next(
                    (
                        item["hwnd"]
                        for item in visible_buttons
                        if item["id"] == getattr(ui, "ID_PRIMARY", 101)
                    ),
                    visible_buttons[0]["hwnd"] if visible_buttons else 0,
                )
                # The ring comes from ODS_FOCUS, so the primary button must
                # really own keyboard focus at each scale.
                if focus_primary:
                    _set_focus(focus_primary)
                _pump(window, 0.25)
                snapshot = _focus_snapshot(window)
                report["checks"]["focus_by_scale"][str(percent)] = snapshot
                if percent == 100:
                    report["checks"]["focus_before"] = snapshot
                focus_path = out / f"live-failure-safe-focus@{percent}.png"
                focus_capture = _capture_best(window.hwnd, focus_path)
                focus_capture.update(
                    {
                        "state": "failure-safe-focus",
                        "scale": scale,
                        "expected_size": list(ui.card_size(scale)),
                        "client_rect": list(_client_screen_rect(window.hwnd)),
                        "window_rect": _window_rect(window.hwnd),
                        "window_visible": bool(_is_window_visible(window.hwnd)),
                        "monitor_dpi": int(_get_dpi_for_window(window.hwnd) or 0),
                        "buttons": _button_snapshot(window),
                        "focus": snapshot,
                    }
                )
                report["captures"].append(focus_capture)

            report["checks"]["hover_by_scale"] = {}
            for scale in report["scales"]:
                percent = int(round(scale * 100))
                _set_state(window, safe, scale)
                visible_buttons = _button_snapshot(window)
                primary = next(
                    (
                        item["hwnd"]
                        for item in visible_buttons
                        if item["id"] == getattr(ui, "ID_PRIMARY", 101)
                    ),
                    visible_buttons[0]["hwnd"] if visible_buttons else 0,
                )
                hover_record: dict = {"attempted": False}
                if primary:
                    hover_record = _physical_hover(window, primary)
                report["checks"]["hover_by_scale"][str(percent)] = hover_record
                if percent == 100:
                    report["checks"]["hover_state"] = {
                        "hover": bool(hover_record.get("hover")),
                        "message_posted": False,
                        "physical_cursor": bool(hover_record.get("set_cursor")),
                        "subclassed": bool(hover_record.get("subclassed")),
                    }
                hover_path = out / f"live-failure-safe-hover@{percent}.png"
                hover_capture = _capture_best(window.hwnd, hover_path)
                hover_capture.update(
                    {
                        "state": "failure-safe-hover",
                        "scale": scale,
                        "expected_size": list(ui.card_size(scale)),
                        "client_rect": list(_client_screen_rect(window.hwnd)),
                        "window_rect": _window_rect(window.hwnd),
                        "window_visible": bool(_is_window_visible(window.hwnd)),
                        "monitor_dpi": int(_get_dpi_for_window(window.hwnd) or 0),
                        "buttons": _button_snapshot(window),
                    }
                )
                report["captures"].append(hover_capture)
                _restore_cursor(window, hover_record)

            if focus_primary:
                _post_message(focus_primary, WM_KEYDOWN, VK_TAB, 0)
                _pump(window, 0.40)
                report["checks"]["tab_focus_after"] = _focus_snapshot(window)

            # One CardWindow instance for the whole process matters: the product
            # registers a fixed window class whose proc is bound to the instance.
            # Creating a second CardWindow would keep routing messages to the
            # first object, so every check below reuses this window.
            busy_state = ui.ViewState(
                phase_id="swap",
                version=args.version,
                done=42,
                total=100,
            )
            _set_state(window, busy_state, 1.0)
            _send_message(window.hwnd, WM_CLOSE, 0, 0)
            _pump(window, 0.05)
            report["checks"]["busy_close_ignored"] = bool(_is_window(window.hwnd))
            _set_state(window, safe, 1.0)

            report["status"] = "captured"
            _write_json(report_path, report)

            if args.hold_marker:
                report["hold"] = _hold(
                    window,
                    scenarios,
                    args.version,
                    Path(args.hold_marker),
                    Path(args.hold_stop or (out / "uia-stop")),
                    args.hold_seconds,
                )
                if report["hold"]["timed_out"]:
                    report["status"] = "hold-timeout"
                    _write_json(report_path, report)
                    print("held card timed out waiting for the UIA stop file", file=sys.stderr)
                    return 3

            # The UIA probe has finished (or no hold was requested). Closing a
            # terminal card must actually destroy it; this is the last check
            # because it invalidates the window.
            _set_state(window, safe, 1.0)
            _send_message(window.hwnd, WM_CLOSE, 0, 0)
            _pump(window, 0.05)
            report["checks"]["terminal_close_destroys"] = not bool(
                _is_window(window.hwnd)
            )
        finally:
            window.destroy()

        report["status"] = "ok"
        report["generated_at"] = _now()
        _write_json(report_path, report)
        print(f"live evidence complete: {len(report['captures'])} images")
        return 0
    except Exception:
        report["status"] = "error"
        report["error"] = traceback.format_exc()
        report["generated_at"] = _now()
        try:
            _write_json(report_path, report)
        finally:
            print(report["error"], file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
