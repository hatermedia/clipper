"""Clipper's compact update window: one small native card, no toolkit.

Why this module exists
----------------------
The stable launcher is the only process that survives the install-directory swap,
so it is the only thing that can honestly show progress while an update is
applied. It ships as its own PyInstaller bundle and must never import from the
payload it may be repairing, so this window is plain Win32 + GDI through
``ctypes``: no Qt, no tkinter, no extra runtime.

Design
------
One card, 384x176 DIP, following the shipped desktop tokens
(``src/clipper/desktop_theme.py``): near-black ``#1a1a1a``, 1px ``#3a3a3a``
border, Inter for text, accent ``#2f9bff``. The mark is the product icon, the
wordmark is ``CLIPPER`` in Inter Bold with wide tracking, the phase is the
largest text, and there is exactly one bar.

Honesty rules
-------------
* A determinate bar exists only for work whose total size is known (file bytes
  being verified or carried forward). Everything else is an indeterminate bar.
* No percentage is shown unless it is measured.
* A failure never shows a progress bar; it shows a plain reason and only the
  actions that are safe for the install state that was proven.

Layout is computed by :func:`layout` and painted by :func:`paint`, so the same
code produces the on-screen card and the DPI captures used as review evidence
(see :func:`capture`).
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, NamedTuple

# --------------------------------------------------------------------------- #
# Tokens (mirrors desktop_theme.COLORS; the updater surface reuses them)
# --------------------------------------------------------------------------- #
C_APP = 0x1A1A1A
C_SURFACE = 0x202020
C_LINE = 0x3A3A3A
C_INSET = 0x171717
C_TEXT = 0xF2F2F2
C_SECONDARY = 0xC6C6CB
C_MUTED = 0x9AA0A8
C_ACCENT = 0x2F9BFF
C_DANGER = 0xF07A7A
# Filled-button states. Hover darkens and press lightens so the dark on-accent
# label keeps at least 4.5:1 in every state (a darker press would not).
C_ACCENT_HOVER = 0x2E8FE6
C_ACCENT_PRESSED = 0x4FA9FF
# Dark label on the blue accent: 6.0:1, the only >= 4.5 pair with the shipped
# accent (#f2f2f2 on #2f9bff is 2.6:1).
C_ON_ACCENT = C_APP
# Shipped desktop control_border token (#757575): 3.5:1 against the secondary
# fill and 3.8:1 against the card, so the boundary is actually visible.
C_CONTROL_BORDER = 0x757575
C_SURFACE_HOVER = 0x2A2A2A
# Focus ring: dark on the blue fill (6.0:1) and accent on the dark secondary fill
# (5.6:1), so the indicator clears 3:1 against what it sits on.
C_FOCUS_ON_ACCENT = C_ON_ACCENT
C_FOCUS_ON_SURFACE = C_ACCENT

# DIP metrics. Every number here is scaled by the window's DPI factor.
CARD_WIDTH = 384
CARD_HEIGHT = 192
PAD = 20
MARK = 26
BAR_HEIGHT = 6
BAR_RADIUS = 3
BUTTON_HEIGHT = 30
BUTTON_PRIMARY = 118
BUTTON_SECONDARY = 84
CORNER_RADIUS = 14

WINDOW_CLASS = "ClipperUpdateCard"
WINDOW_TITLE = "Clipper update"

WM_APP_PROGRESS = 0x8000 + 1
WM_APP_FINISHED = 0x8000 + 2
WM_APP_WATCHDOG = 0x8000 + 3

TIMER_MARQUEE = 1
TIMER_AUTOCLOSE = 2
ID_PRIMARY = 101
ID_SECONDARY = 102
# The phase and status lines are native STATIC controls, not painted text, so
# Windows accessibility (MSAA/UIA) exposes them as real names for screen readers.
ID_PHASE = 103
ID_STATUS = 104

# Phase ids name the work, never the copy: update_activate reports the byte
# phases and launcher_entry reports the coordination phases.
PHASE_COPY = {
    "preparing": "Checking the update",
    "rechecking-update": "Checking the update",
    "waiting-for-clipper": "Waiting for Clipper to close",
    "checking-install": "Checking your current install",
    "starting-install": "Installing Clipper",
    "verify-base": "Checking your current install",
    "verify-staged": "Verifying the downloaded files",
    "swap": "Installing Clipper",
    "verify-live": "Verifying the new files",
    "install": "Carrying over your files",
    "verifying-install": "Verifying the new files",
    "starting-clipper": "Starting Clipper",
}

OUTCOME_SUCCESS = "success"
OUTCOME_UNCHANGED = "unchanged"
OUTCOME_ROLLED_BACK = "rolled_back"
OUTCOME_UNRESOLVED = "unresolved"

SAFE_FAILURES = frozenset({OUTCOME_UNCHANGED, OUTCOME_ROLLED_BACK})
_ELLIPSIS = "\u2026"


# --------------------------------------------------------------------------- #
# Model (pure, unit-testable without a window)
# --------------------------------------------------------------------------- #
@dataclass
class ViewState:
    """Everything the card renders. Mutated on the UI thread only."""

    phase_id: str = "preparing"
    version: str = ""
    done: int = 0
    total: int = 0
    outcome: str = ""
    detail: str = ""
    buttons: tuple[str, ...] = ()
    marquee: int = 0
    relaunching: bool = False

    @property
    def busy(self) -> bool:
        return not self.outcome


class Rect(NamedTuple):
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.right and self.y <= py < self.bottom


class CardLayout(NamedTuple):
    width: int
    height: int
    pad: int
    mark: Rect
    wordmark: Rect
    version: Rect
    headline: Rect
    bar: Rect
    status: Rect
    buttons: tuple[tuple[Rect, str, int], ...]


def card_size(scale: float) -> tuple[int, int]:
    """Window size in device pixels for a DPI *scale* (1.0 = 96 DPI)."""

    return max(1, round(CARD_WIDTH * scale)), max(1, round(CARD_HEIGHT * scale))


def phase_label(phase_id: str, version: str = "") -> str:
    """User-facing phase text; unknown phases fall back to the neutral one."""

    base = PHASE_COPY.get(phase_id) or PHASE_COPY["preparing"]
    if base == "Installing Clipper" and version:
        return f"Installing Clipper {version}"
    return base


def bar_mode(total: int) -> str:
    return "determinate" if total > 0 else "indeterminate"


def bar_fraction(done: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return max(0.0, min(1.0, float(done) / float(total)))


def percent_text(done: int, total: int) -> str:
    """Measured percentage, or nothing at all when the size is unknown."""

    if total <= 0:
        return ""
    return f"{int(bar_fraction(done, total) * 100)}%"


# One actionable line under the bar. It is a real native static control, so this
# is also what a screen reader reads; it never claims progress that was not
# measured and never leaves the user without the next step.
BUSY_HINT = "You don't need to do anything."
KEEP_WORKING_HINT = "Open Clipper to keep working."
RESTORED = "Your previous version was restored"
# The unresolved state offers no in-card action, so the copy names the only real
# route: the installed Start-menu shortcut runs the authenticated repair on launch.
REPAIR_HINT = "Open Clipper from the Windows Start menu to try repair."


def headline_text(state: ViewState) -> str:
    """The prominent line: what is happening, or what the result is."""

    if state.busy:
        return phase_label(state.phase_id, state.version)
    if state.outcome == OUTCOME_SUCCESS:
        return "Clipper is up to date"
    if state.outcome == OUTCOME_ROLLED_BACK:
        # The swap started and the signed base is live again: that is a restore,
        # not a no-op, and it must not be described as "nothing changed".
        return RESTORED
    if state.outcome == OUTCOME_UNCHANGED:
        return "Couldn't install the update"
    if state.outcome == OUTCOME_UNRESOLVED:
        return "The update needs repair"
    return "Clipper update"


def status_text(state: ViewState) -> str:
    """The quiet line: measured progress, or the reason plus the next action."""

    if state.busy:
        measured = percent_text(state.done, state.total)
        if measured:
            return f"{measured} of this step. {BUSY_HINT}"
        return BUSY_HINT
    if state.outcome == OUTCOME_SUCCESS:
        return "Starting Clipper" + _ELLIPSIS
    if state.outcome == OUTCOME_UNCHANGED:
        if state.relaunching:
            return f"{reason_text(state)} Nothing was changed. Clipper is opening again."
        return f"{reason_text(state)} Nothing was changed. {KEEP_WORKING_HINT}"
    if state.outcome == OUTCOME_ROLLED_BACK:
        if state.relaunching:
            return f"{reason_text(state)} Clipper is opening again."
        return f"{reason_text(state)} {KEEP_WORKING_HINT}"
    if state.outcome == OUTCOME_UNRESOLVED:
        return f"{reason_text(state)} {REPAIR_HINT}"
    return ""


def reason_text(state: ViewState) -> str:
    """Plain reason for a stopped update. Never a path, code or type name."""

    if state.detail:
        return state.detail
    if state.outcome == OUTCOME_UNRESOLVED:
        return "The update could not be verified."
    return "The update stopped before it changed anything."


def layout(state: ViewState, scale: float = 1.0) -> CardLayout:
    """Compute every rectangle in device pixels. Pure and DPI-parameterised."""

    def s(value: float) -> int:
        return int(round(value * scale))

    width, height = card_size(scale)
    pad = s(PAD)
    mark = Rect(pad, s(22), s(MARK), s(MARK))
    wordmark = Rect(mark.right + s(10), s(20), s(96), s(16))
    version = Rect(width - pad - s(84), s(22), s(84), s(14))
    # The headline owns the full text width: the measured percentage lives on the
    # status line, so a long phase is never squeezed by a reserved column.
    headline = Rect(pad, s(56), width - 2 * pad, s(22))
    bar = Rect(pad, s(88), width - 2 * pad, s(BAR_HEIGHT))
    status = Rect(pad, s(100), width - 2 * pad, s(48))
    buttons: list[tuple[Rect, str, int]] = []
    if not state.busy and state.buttons:
        y = height - pad - s(BUTTON_HEIGHT) + s(8)
        x = width - pad
        # ``state.buttons`` is ordered primary-first; draw right to left so the
        # primary action sits at the right edge, where Windows puts it. The
        # identifier emitted here is the real child-control id, shared with
        # creation, drawing and command handling: a separate index would hide the
        # controls because ``_buttons`` is keyed by control id.
        for index, label in enumerate(state.buttons):
            # Only a real choice gets the primary width; a lone "Close" is a
            # secondary action, so it keeps the secondary width and is not
            # dressed up as the chosen one.
            chosen = index == 0 and len(state.buttons) > 1
            w = s(BUTTON_PRIMARY if chosen else BUTTON_SECONDARY)
            ident = ID_PRIMARY if index == 0 else ID_SECONDARY
            x -= w
            buttons.append((Rect(x, y, w, s(BUTTON_HEIGHT)), label, ident))
            x -= s(8)
    return CardLayout(
        width=width,
        height=height,
        pad=pad,
        mark=mark,
        wordmark=wordmark,
        version=version,
        headline=headline,
        bar=bar,
        status=status,
        buttons=tuple(buttons),
    )


# --------------------------------------------------------------------------- #
# Windows plumbing
# --------------------------------------------------------------------------- #
_IS_WINDOWS = os.name == "nt"

# DrawText format flags. These are plain integers, and ``_text`` uses them in a
# default argument that Python evaluates when this module is imported, so they
# must exist on every platform rather than only where the Win32 libraries load.
DT_LEFT = 0x00000000
DT_CENTER = 0x00000001
DT_RIGHT = 0x00000002
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020
DT_WORDBREAK = 0x00000010
DT_END_ELLIPSIS = 0x00008000
DT_NOPREFIX = 0x00000800


def _console_is_ours(process_count: int, has_console: bool) -> bool:
    """True only when this process is the sole owner of the console.

    A shortcut launch gets its own console (count 1) and nothing reads it, so it
    can be hidden. A launch from an existing terminal shares that console (count
    > 1); hiding it would erase the user's terminal, so it is never touched.
    """

    return bool(has_console) and process_count == 1


def hide_own_console() -> bool:
    """Hide a console this process exclusively owns. Never raises."""

    if not _IS_WINDOWS:
        return False
    try:
        handle = kernel32.GetConsoleWindow()
        if not handle:
            return False
        buffer = (wintypes.DWORD * 16)()
        count = int(kernel32.GetConsoleProcessList(buffer, 16))
        if not _console_is_ours(count, True):
            return False
        return bool(user32.ShowWindow(handle, SW_HIDE))
    except Exception:  # noqa: BLE001 - cosmetic only, never block a launch
        return False


if _IS_WINDOWS:  # pragma: no cover - exercised on Windows only
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(
        LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", wintypes.HDC),
            ("fErase", wintypes.BOOL),
            ("rcPaint", wintypes.RECT),
            ("fRestore", wintypes.BOOL),
            ("fIncUpdate", wintypes.BOOL),
            ("rgbReserved", ctypes.c_byte * 32),
        ]

    class DRAWITEMSTRUCT(ctypes.Structure):
        _fields_ = [
            ("CtlType", wintypes.UINT),
            ("CtlID", wintypes.UINT),
            ("itemID", wintypes.UINT),
            ("itemAction", wintypes.UINT),
            ("itemState", wintypes.UINT),
            ("hwndItem", wintypes.HWND),
            ("hDC", wintypes.HDC),
            ("rcItem", wintypes.RECT),
            ("itemData", ctypes.c_size_t),
        ]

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

    class TRACKMOUSEEVENT(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("hwndTrack", wintypes.HWND),
            ("dwHoverTime", wintypes.DWORD),
        ]

    MSG = wintypes.MSG
    RECT = wintypes.RECT

    WS_POPUP = 0x80000000
    WS_CHILD = 0x40000000
    WS_CLIPCHILDREN = 0x02000000
    WS_TABSTOP = 0x00010000
    WS_VISIBLE = 0x10000000
    WS_EX_APPWINDOW = 0x00040000
    WS_EX_CONTROLPARENT = 0x00010000
    BS_OWNERDRAW = 0x0000000B
    ODS_SELECTED = 0x0001
    ODS_FOCUS = 0x0010
    WM_CREATE = 0x0001
    WM_DESTROY = 0x0002
    WM_PAINT = 0x000F
    WM_CLOSE = 0x0010
    WM_QUIT = 0x0012
    WM_DRAWITEM = 0x002B
    WM_CTLCOLORSTATIC = 0x0138
    WM_SETFONT = 0x0030
    WM_GETOBJECT = 0x003D
    WM_COMMAND = 0x0111
    WM_TIMER = 0x0113
    WM_KEYDOWN = 0x0100
    WM_MOUSEMOVE = 0x0200
    WM_MOUSELEAVE = 0x02A3
    WM_DPICHANGED = 0x02E0
    BM_CLICK = 0x00F5
    VK_RETURN = 0x0D
    VK_ESCAPE = 0x1B
    SW_HIDE = 0
    SW_SHOW = 5
    SS_LEFT = 0x00000000
    SS_CENTERIMAGE = 0x00000200
    EVENT_OBJECT_NAMECHANGE = 0x800C
    EVENT_OBJECT_LIVEREGIONCHANGED = 0x8019
    OBJID_CLIENT = -4
    CHILDID_SELF = 0
    # HRESULTs we distinguish when entering the OLE apartment the accessibility
    # layer marshals through.
    S_OK = 0
    S_FALSE = 1
    TRANSPARENT = 1
    NULL_BRUSH = 5
    NULL_PEN = 8
    DIB_RGB_COLORS = 0
    IMAGE_ICON = 1
    LR_DEFAULTCOLOR = 0
    LR_LOADFROMFILE = 0x0010
    FR_PRIVATE = 0x10
    GWLP_WNDPROC = -4
    TME_LEAVE = 0x00000002
    SM_CXSCREEN = 0
    SM_CYSCREEN = 1
    DI_NORMAL = 0x0003
    PS_SOLID = 0
    DEFAULT_CHARSET = 1
    CLEARTYPE_QUALITY = 5
    FW_NORMAL = 400
    FW_SEMIBOLD = 600
    FW_BOLD = 700
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    SWP_SHOWWINDOW = 0x0040

    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    user32.CallWindowProcW.restype = LRESULT
    user32.CallWindowProcW.argtypes = [
        ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
        wintypes.WPARAM, wintypes.LPARAM,
    ]
    user32.SendMessageW.restype = LRESULT
    user32.SendMessageW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    user32.PostMessageW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    user32.GetMessageW.argtypes = [
        ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
    ]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.IsDialogMessageW.argtypes = [wintypes.HWND, ctypes.POINTER(MSG)]
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.SetFocus.argtypes = [wintypes.HWND]
    user32.SetTimer.restype = ctypes.c_uint
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_uint]
    user32.InvalidateRect.argtypes = [
        wintypes.HWND, ctypes.POINTER(RECT), wintypes.BOOL
    ]
    user32.BeginPaint.restype = wintypes.HDC
    user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.DrawTextW.argtypes = [
        wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
        ctypes.POINTER(RECT), wintypes.UINT,
    ]
    user32.DrawIconEx.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.HICON,
        ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.HBRUSH, wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.LoadCursorW.restype = wintypes.HANDLE
    user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetDpiForWindow.restype = ctypes.c_uint
    user32.SetProcessDPIAware.restype = wintypes.BOOL
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.SetWindowLongPtrW.argtypes = [
        wintypes.HWND, ctypes.c_int, ctypes.c_void_p
    ]
    user32.TrackMouseEvent.restype = wintypes.BOOL
    user32.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
    user32.NotifyWinEvent.restype = None
    user32.NotifyWinEvent.argtypes = [
        wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG
    ]
    user32.SetWindowTextW.restype = wintypes.BOOL

    gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    gdi32.CreatePen.restype = wintypes.HPEN
    gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.GetStockObject.restype = wintypes.HGDIOBJ
    gdi32.GetStockObject.argtypes = [ctypes.c_int]
    gdi32.CreateFontW.restype = wintypes.HFONT
    gdi32.CreateFontW.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.RoundRect.restype = wintypes.BOOL
    gdi32.RoundRect.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int,
    ]
    gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
    gdi32.CreateRoundRectRgn.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int,
    ]
    gdi32.SetTextCharacterExtra.restype = ctypes.c_int
    gdi32.SetTextCharacterExtra.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.AddFontResourceExW.restype = ctypes.c_int
    gdi32.AddFontResourceExW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID
    ]

    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetConsoleWindow.restype = wintypes.HWND
    kernel32.GetConsoleProcessList.restype = wintypes.DWORD
    kernel32.GetConsoleProcessList.argtypes = [
        ctypes.POINTER(wintypes.DWORD), wintypes.DWORD
    ]

    ole32.OleInitialize.restype = ctypes.c_long
    ole32.OleInitialize.argtypes = [wintypes.LPVOID]
    ole32.OleUninitialize.restype = None
    ole32.OleUninitialize.argtypes = []

    # The MSAA object handoff. ``LresultFromObject`` is exported by oleacc, not
    # ole32, and the interface it marshals is IAccessible.
    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    IID_IACCESSIBLE = GUID(
        0x618736E0, 0x3C3D, 0x11CF,
        (ctypes.c_ubyte * 8)(0x81, 0x0C, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71),
    )

    oleacc = ctypes.WinDLL("oleacc", use_last_error=True)
    oleacc.CreateStdAccessibleObject.restype = ctypes.c_long
    oleacc.CreateStdAccessibleObject.argtypes = [
        wintypes.HWND, wintypes.LONG,
        ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    oleacc.LresultFromObject.restype = LRESULT
    oleacc.LresultFromObject.argtypes = [
        ctypes.POINTER(GUID), wintypes.WPARAM, ctypes.c_void_p,
    ]


def _rgb(value: int) -> int:
    """COLORREF is 0x00BBGGRR; the tokens are 0xRRGGBB."""

    red = (value >> 16) & 0xFF
    green = (value >> 8) & 0xFF
    blue = value & 0xFF
    return (blue << 16) | (green << 8) | red


# --------------------------------------------------------------------------- #
# Accessibility plumbing (the card is an MSAA server)
# --------------------------------------------------------------------------- #
def _enter_com_apartment() -> bool:
    """Put the card's thread in an OLE apartment; True when it must be balanced.

    Windows hands the accessible objects of an MSAA server to assistive
    technology by marshaling them with ``LresultFromObject``, and that
    marshaling needs an OLE/COM apartment on the serving thread. A bare Python
    thread has none, so the object handoff in :func:`_std_accessible_lresult`
    cannot work: an apartment is the documented prerequisite for the server, and
    costs one call per card. :func:`_leave_com_apartment` balances it.
    """

    if not _IS_WINDOWS:
        return False
    try:
        result = int(ole32.OleInitialize(None))
    except Exception:  # noqa: BLE001 - no COM means no accessibility, never no card
        return False
    # S_FALSE means this thread already had an apartment. Every successful call,
    # including S_FALSE, is balanced by exactly one OleUninitialize.
    return result in (S_OK, S_FALSE)


def _leave_com_apartment() -> None:
    """Balance :func:`_enter_com_apartment`. Never raises."""

    if not _IS_WINDOWS:
        return
    try:
        ole32.OleUninitialize()
    except Exception:  # noqa: BLE001 - teardown is best effort
        pass


def _release_com(pointer) -> None:
    """Call ``IUnknown::Release`` through the object's own vtable. Never raises.

    ``CreateStdAccessibleObject`` hands back one owned reference, and the
    references ``LresultFromObject`` adds belong to the marshaling and the
    client. Slot 2 is Release in every COM vtable, so this drops only the
    reference the card created.
    """

    try:
        vtable = ctypes.cast(
            pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
        ).contents
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
        release(pointer)
    except Exception:  # noqa: BLE001 - a failed Release must never close a card
        pass


def _std_accessible_lresult(hwnd, wparam) -> int:
    """The ``WM_GETOBJECT``/``OBJID_CLIENT`` answer: a marshaled IAccessible, or 0.

    The card is one custom window that hosts four stock controls, and the
    documented answer for a window in that position is a standard accessible
    object: ``CreateStdAccessibleObject`` for the client area, handed to the
    accessibility framework with ``LresultFromObject``, then released so only the
    marshaled references remain. Answering ``0`` instead tells the framework the
    window has no accessible content at all, which is what leaves its host and
    every child as a bare ``Pane``.

    ``0`` stays the answer whenever oleacc cannot build or marshal the object: a
    broken accessibility layer must never break the card.
    """

    if not _IS_WINDOWS:
        return 0
    try:
        sample = ctypes.c_void_p()
        created = int(oleacc.CreateStdAccessibleObject(
            hwnd, OBJID_CLIENT,
            ctypes.byref(IID_IACCESSIBLE), ctypes.byref(sample),
        ))
        if created != S_OK or not sample:
            return 0
        try:
            lresult = int(oleacc.LresultFromObject(
                ctypes.byref(IID_IACCESSIBLE), wparam, sample,
            ))
        finally:
            _release_com(sample)
    except Exception:  # noqa: BLE001 - accessibility is never allowed to crash a card
        return 0
    # LresultFromObject reports failure as a negative HRESULT; only a real
    # marshaled reference may be returned as the message result.
    return lresult if lresult > 0 else 0


# --------------------------------------------------------------------------- #
# Fonts
# --------------------------------------------------------------------------- #
_FONTS_LOADED = False


def _fonts_dir() -> Path | None:
    base = getattr(sys, "_MEIPASS", None)
    candidates = []
    if base:
        candidates.append(Path(base) / "clipper" / "assets" / "fonts")
    candidates.append(Path(__file__).resolve().parent / "assets" / "fonts")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _font_family() -> str:
    """Register Inter privately for this process; fall back to Segoe UI."""

    global _FONTS_LOADED
    if not _IS_WINDOWS:
        return "Segoe UI"
    if _FONTS_LOADED:
        return "Inter"
    folder = _fonts_dir()
    if folder is None:
        return "Segoe UI"
    loaded = 0
    for name in ("Inter-Regular.ttf", "Inter-Bold.ttf"):
        path = folder / name
        if path.is_file():
            loaded += int(gdi32.AddFontResourceExW(str(path), FR_PRIVATE, None) or 0)
    _FONTS_LOADED = loaded > 0
    return "Inter" if _FONTS_LOADED else "Segoe UI"


class _Fonts:
    """Device-pixel fonts for one DPI scale, cached for the process lifetime."""

    instances: dict[float, "_Fonts"] = {}

    def __init__(self, scale: float) -> None:
        family = _font_family()
        self.scale = scale
        self.ui = self._make(family, 13, FW_NORMAL)
        self.strong = self._make(family, 15, FW_SEMIBOLD)
        self.caption = self._make(family, 12, FW_NORMAL)
        self.wordmark = self._make(family, 12, FW_BOLD)
        self.button = self._make(family, 12, FW_SEMIBOLD)

    @classmethod
    def for_scale(cls, scale: float) -> "_Fonts":
        key = round(float(scale), 3)
        fonts = cls.instances.get(key)
        if fonts is None:
            fonts = cls(key)
            cls.instances[key] = fonts
        return fonts

    def _make(self, family: str, px: int, weight: int):
        # A negative height asks GDI for that character height in device pixels.
        return gdi32.CreateFontW(
            -int(round(px * self.scale)), 0, 0, 0, weight,
            0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, family,
        )


# --------------------------------------------------------------------------- #
# Painting
# --------------------------------------------------------------------------- #
def _fill_round(hdc, rect: Rect, color: int, radius: int) -> None:
    brush = gdi32.CreateSolidBrush(_rgb(color))
    if not brush:
        return
    old_brush = gdi32.SelectObject(hdc, brush)
    # A NULL_PEN clears the outline: RoundRect then paints only the fill. The
    # brush must stay selected here; clearing it would leave the shape unpainted.
    old_pen = gdi32.SelectObject(hdc, gdi32.GetStockObject(NULL_PEN))
    try:
        # RoundRect sizes its corner ellipse, it does not take a radius: passing
        # ``radius`` would paint a corner that is half the specified one.
        diameter = radius * 2
        gdi32.RoundRect(hdc, rect.x, rect.y, rect.right, rect.bottom,
                        diameter, diameter)
    finally:
        # Deselect in reverse order, then free the only owned object.
        if old_pen:
            gdi32.SelectObject(hdc, old_pen)
        if old_brush:
            gdi32.SelectObject(hdc, old_brush)
        gdi32.DeleteObject(brush)


def _stroke_round(
    hdc, rect: Rect, color: int, radius: int, thickness: int = 1
) -> None:
    pen = gdi32.CreatePen(PS_SOLID, max(1, int(thickness)), _rgb(color))
    if not pen:
        return
    old_pen = gdi32.SelectObject(hdc, pen)
    old_brush = gdi32.SelectObject(hdc, gdi32.GetStockObject(NULL_BRUSH))
    try:
        # The corner ellipse is sized in device pixels; the 14 DIP card radius
        # only survives if the diameter is passed here.
        diameter = radius * 2
        gdi32.RoundRect(hdc, rect.x, rect.y, rect.right - 1, rect.bottom - 1,
                        diameter, diameter)
    finally:
        if old_brush:
            gdi32.SelectObject(hdc, old_brush)
        if old_pen:
            gdi32.SelectObject(hdc, old_pen)
        gdi32.DeleteObject(pen)


def _text(
    hdc,
    text: str,
    rect: Rect,
    font,
    color: int,
    flags: int = DT_LEFT | DT_SINGLELINE | DT_VCENTER,
    letter_extra: int = 0,
) -> None:
    if not text:
        return
    old = gdi32.SelectObject(hdc, font)
    gdi32.SetTextColor(hdc, _rgb(color))
    gdi32.SetBkMode(hdc, TRANSPARENT)
    if letter_extra:
        gdi32.SetTextCharacterExtra(hdc, letter_extra)
    box = RECT(rect.x, rect.y, rect.right, rect.bottom)
    user32.DrawTextW(hdc, text, -1, ctypes.byref(box), flags | DT_NOPREFIX)
    if letter_extra:
        gdi32.SetTextCharacterExtra(hdc, 0)
    gdi32.SelectObject(hdc, old)


def _is_primary(ident: int, frame: CardLayout) -> bool:
    """Accent only for a chosen action; a lone "Close" stays neutral."""

    return ident == ID_PRIMARY and len(frame.buttons) > 1


def _draw_button(
    hdc, rect: Rect, label: str, fonts: _Fonts, scale: float, *,
    primary: bool, hover: bool = False, pressed: bool = False,
    focused: bool = False,
) -> None:
    radius = max(1, int(round(6 * scale)))
    fill = C_ACCENT if primary else C_SURFACE
    if pressed:
        fill = C_ACCENT_PRESSED if primary else C_INSET
    elif hover:
        fill = C_ACCENT_HOVER if primary else C_SURFACE_HOVER
    _fill_round(hdc, rect, fill, radius)
    if not primary:
        # Visible boundary against both the card and the fill (3.5:1).
        _stroke_round(hdc, rect, C_CONTROL_BORDER, radius)
    _text(
        hdc, label, rect, fonts.button, C_ON_ACCENT if primary else C_TEXT,
        DT_CENTER | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS,
    )
    if focused:
        # DESIGN.md §13: focus is a 2 px inner ring. Both the inset and the ring
        # thickness are DIP metrics, so they scale with the card instead of
        # staying one device pixel wide at 150 percent.
        inset = max(1, int(round(2 * scale)))
        thickness = max(1, int(round(2 * scale)))
        ring = Rect(
            rect.x + inset, rect.y + inset,
            rect.w - 2 * inset, rect.h - 2 * inset,
        )
        _stroke_round(
            hdc, ring, C_FOCUS_ON_ACCENT if primary else C_FOCUS_ON_SURFACE,
            max(1, radius - inset), thickness,
        )


def _marquee_block(frame: CardLayout, marquee: int, scale: float) -> Rect | None:
    """The accent block of an indeterminate bar at *marquee* device pixels.

    The block starts *inside* the track: frame zero is a real frame, so it has to
    look like one. A still capture or the card's first paint must show the
    travelling block, not an empty bar, which is why the offset moves the block
    right from ``bar.x`` instead of sliding it in from outside the track.
    """

    if frame.bar.w <= 0:
        return None
    radius = max(1, int(round(BAR_RADIUS * scale)))
    block = max(int(round(frame.bar.w * 0.3)), radius * 4)
    # One trip across the track plus one block leaving it, then it restarts.
    travel = frame.bar.w + block
    offset = int(marquee) % travel
    x = frame.bar.x + offset
    left = max(x, frame.bar.x)
    right = min(x + block, frame.bar.right)
    if right <= left:
        return None
    return Rect(left, frame.bar.y, right - left, frame.bar.h)


def _paint_bar(hdc, frame: CardLayout, state: ViewState, scale: float) -> None:
    radius = max(1, int(round(BAR_RADIUS * scale)))
    _fill_round(hdc, frame.bar, C_INSET, radius)
    if bar_mode(state.total) == "determinate":
        fraction = bar_fraction(state.done, state.total)
        if fraction <= 0:
            return
        width = max(radius * 2, int(round(frame.bar.w * fraction)))
        width = min(width, frame.bar.w)
        _fill_round(
            hdc, Rect(frame.bar.x, frame.bar.y, width, frame.bar.h),
            C_ACCENT, radius,
        )
        return
    # Indeterminate: a block travelling left to right. Motion only, never a
    # number, because the real size is unknown.
    block = _marquee_block(frame, state.marquee, scale)
    if block is not None:
        _fill_round(hdc, block, C_ACCENT, radius)


def paint(hdc, state: ViewState, scale: float, mark=None, text: bool = True) -> None:
    """Draw the whole card into *hdc* (window or capture surface).

    ``text=False`` is used by the live window, where the phase and status lines
    are real native static controls so Windows accessibility can read them; the
    capture path keeps ``text=True`` and draws the same strings itself.
    """

    frame = layout(state, scale)
    fonts = _Fonts.for_scale(scale)
    _fill_round(
        hdc, Rect(0, 0, frame.width, frame.height), C_APP,
        int(round(CORNER_RADIUS * scale)),
    )
    _stroke_round(
        hdc, Rect(0, 0, frame.width, frame.height), C_LINE,
        int(round(CORNER_RADIUS * scale)),
    )

    if mark is not None:
        user32.DrawIconEx(
            hdc, frame.mark.x, frame.mark.y, mark,
            frame.mark.w, frame.mark.h, 0, None, DI_NORMAL,
        )

    _text(
        hdc, "CLIPPER", frame.wordmark, fonts.wordmark, C_TEXT,
        letter_extra=int(round(2 * scale)),
    )
    if state.version:
        _text(
            hdc, state.version, frame.version, fonts.caption, C_MUTED,
            DT_RIGHT | DT_SINGLELINE | DT_VCENTER,
        )

    if state.busy:
        _paint_bar(hdc, frame, state, scale)

    if text:
        headline_color = (
            C_DANGER if state.outcome == OUTCOME_UNRESOLVED else C_TEXT
        )
        _text(
            hdc, headline_text(state), frame.headline, fonts.strong, headline_color,
            DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS,
        )
        body = status_text(state)
        if body:
            _text(
                hdc, body, frame.status, fonts.caption, C_SECONDARY,
                DT_LEFT | DT_WORDBREAK,
            )

    for rect, label, ident in frame.buttons:
        _draw_button(
            hdc, rect, label, fonts, scale,
            primary=_is_primary(ident, frame),
        )


# --------------------------------------------------------------------------- #
# PNG capture (review evidence; no window required)
# --------------------------------------------------------------------------- #
def _write_png(path: Path, width: int, height: int, rgba: bytes) -> None:
    raw = bytearray()
    stride = width * 4
    for row in range(height):
        raw.append(0)
        raw.extend(rgba[row * stride : (row + 1) * stride])

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def _corner_mask(width: int, height: int, radius: int) -> bytes:
    """Alpha for a rounded card, so captures match the window's real shape."""

    mask = bytearray(width * height)
    covered = 255
    for y in range(height):
        for x in range(width):
            cx = min(x, width - 1 - x)
            cy = min(y, height - 1 - y)
            if cx >= radius or cy >= radius:
                mask[y * width + x] = covered
                continue
            dx = radius - cx
            dy = radius - cy
            mask[y * width + x] = (
                covered if dx * dx + dy * dy <= radius * radius else 0
            )
    return bytes(mask)


ICON_FILE = "icon.ico"


def _mark_source() -> Path | None:
    """An .ico usable for capture from a source checkout as well as a bundle."""

    base = getattr(sys, "_MEIPASS", None)
    roots = []
    if base:
        roots.append(Path(base))
    module_dir = Path(__file__).resolve().parent
    roots.extend([module_dir, module_dir.parent.parent / "packaging"])
    for root in roots:
        candidate = root / ICON_FILE
        if candidate.is_file():
            return candidate
    return None


def _is_frozen() -> bool:
    """True inside the packaged launcher, where the module owns the product icon."""

    return bool(getattr(sys, "frozen", False) or getattr(sys, "_MEIPASS", None))


def _module_icon(size: int):
    """This process's own icon resource, or None.

    Only the packaged launcher may be asked for it: started from a source
    checkout the module is ``python.exe`` and this resource is the Python icon.
    """

    try:
        module = kernel32.GetModuleHandleW(None)
        return user32.LoadImageW(
            module, ctypes.cast(1, wintypes.LPCWSTR), IMAGE_ICON, size, size,
            LR_DEFAULTCOLOR,
        )
    except Exception:  # noqa: BLE001
        return None


def load_mark(size: int):
    """The Clipper icon for this process, or None when no honest mark exists.

    The packaged launcher embeds the product icon as its own resource and uses
    it. A source checkout has no such resource -- the module there is the Python
    interpreter -- so it loads the shipped ``packaging/icon.ico`` instead;
    drawing the interpreter's icon would misbrand the card. When neither is
    available the card shows no mark rather than someone else's icon.
    """

    if not _IS_WINDOWS:
        return None
    if _is_frozen():
        icon = _module_icon(size)
        if icon:
            return icon
    source = _mark_source()
    if source is None:
        return None
    try:
        return user32.LoadImageW(
            None, str(source), IMAGE_ICON, size, size,
            LR_LOADFROMFILE | LR_DEFAULTCOLOR,
        )
    except Exception:  # noqa: BLE001
        return None


def render_state(state: ViewState, scale: float) -> tuple[int, int, bytes]:
    """Render one state to RGBA bytes at *scale*. No window is shown."""

    if not _IS_WINDOWS:
        raise RuntimeError("native capture requires Windows")
    width, height = card_size(scale)
    info = BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    info.bmiHeader.biWidth = width
    info.bmiHeader.biHeight = -height
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = DIB_RGB_COLORS
    bits = ctypes.c_void_p()
    screen = user32.GetDC(None)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateDIBSection(
        memory, ctypes.byref(info), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
    )
    if not memory or not bitmap or not bits:
        raise RuntimeError("could not create the capture surface")
    old = gdi32.SelectObject(memory, bitmap)
    try:
        paint(memory, state, scale, mark=load_mark(int(round(MARK * scale))))
        buffer = ctypes.string_at(bits, width * height * 4)
        mask = _corner_mask(width, height, int(round(CORNER_RADIUS * scale)))
        rgba = bytearray(width * height * 4)
        for index in range(width * height):
            rgba[index * 4] = buffer[index * 4 + 2]
            rgba[index * 4 + 1] = buffer[index * 4 + 1]
            rgba[index * 4 + 2] = buffer[index * 4]
            rgba[index * 4 + 3] = mask[index]
        return width, height, bytes(rgba)
    finally:
        gdi32.SelectObject(memory, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(None, screen)


def capture_scenarios(version: str = "0.9.13") -> dict[str, ViewState]:
    """The states the design review needs, with representative content."""

    return {
        "working-determinate": ViewState(
            phase_id="install", version=version, done=42, total=100
        ),
        "working-indeterminate": ViewState(
            phase_id="waiting-for-clipper", version=version
        ),
        "success": ViewState(
            phase_id="starting-clipper", version=version, outcome=OUTCOME_SUCCESS
        ),
        "failure-safe": ViewState(
            phase_id="swap",
            version=version,
            outcome=OUTCOME_UNCHANGED,
            detail="Windows was still using the install folder.",
            buttons=("Open Clipper", "Close"),
        ),
        "failure-restored": ViewState(
            phase_id="swap",
            version=version,
            outcome=OUTCOME_ROLLED_BACK,
            detail="The update stopped before it changed anything.",
            buttons=("Open Clipper", "Close"),
        ),
        "failure-unresolved": ViewState(
            phase_id="swap",
            version=version,
            outcome=OUTCOME_UNRESOLVED,
            detail="The installed files no longer match the last verified release.",
            buttons=("Close",),
        ),
    }


def capture(
    out_dir: Path | str,
    scales: tuple[float, ...] = (1.0, 1.5),
    version: str = "0.9.13",
) -> list[Path]:
    """Write one PNG per state per scale. Returns the written paths."""

    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, state in capture_scenarios(version).items():
        for scale in scales:
            width, height, rgba = render_state(state, scale)
            path = folder / f"{name}@{int(round(scale * 100))}.png"
            _write_png(path, width, height, rgba)
            written.append(path)
    return written


# --------------------------------------------------------------------------- #
# Window + session
# --------------------------------------------------------------------------- #
_BUTTON_STATE: dict[int, dict] = {}


def _track_leave(hwnd) -> None:
    event = TRACKMOUSEEVENT()
    event.cbSize = ctypes.sizeof(TRACKMOUSEEVENT)
    event.dwFlags = TME_LEAVE
    event.hwndTrack = hwnd
    user32.TrackMouseEvent(ctypes.byref(event))


def _button_proc(hwnd, msg, wparam, lparam):
    """Hover tracking for the owner-draw buttons, then the real button proc."""

    key = int(hwnd)
    state = _BUTTON_STATE.get(key)
    if state is not None:
        if msg == WM_MOUSEMOVE and not state["hover"]:
            state["hover"] = True
            _track_leave(hwnd)
            user32.InvalidateRect(hwnd, None, False)
        elif msg == WM_MOUSELEAVE and state["hover"]:
            state["hover"] = False
            user32.InvalidateRect(hwnd, None, False)
    if state is not None and state.get("old"):
        return user32.CallWindowProcW(
            state["old"], hwnd, msg, wparam, lparam
        )
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


class CardWindow:
    """One top-level card window plus the session that owns it."""

    def __init__(
        self, *, version: str = "", reopen: Callable[[], bool] | None = None
    ) -> None:
        self.view = ViewState(version=version)
        self.reopen = reopen
        self.hwnd = None
        self.scale = 1.0
        self._proc = WNDPROC(self._wndproc)
        self._button_proc = WNDPROC(_button_proc)
        self._lock = threading.Lock()
        self._pending: list[tuple[str, int, int]] = []
        self._finish: BaseException | None = None
        self._buttons: dict[int, int] = {}
        self._statics: dict[int, int] = {}
        self._text: dict[int, str] = {}
        self._announced: tuple = ()
        self._panel_brush = None
        self._mark = None
        self._mark_size = 0
        self._watchdog_timer = None
        self._apartment = False

    # -- lifecycle ---------------------------------------------------------
    def create(self) -> bool:
        if not _IS_WINDOWS:
            return False
        # The accessibility layer can only marshal this window's accessible
        # objects from a thread that owns an apartment, so take one before the
        # window exists and give it back if the window never appears.
        self._apartment = _enter_com_apartment()
        built = False
        try:
            self._dpi_awareness()
            instance = kernel32.GetModuleHandleW(None)
            wc = WNDCLASSW()
            wc.style = 0
            wc.lpfnWndProc = self._proc
            wc.hInstance = instance
            wc.hCursor = user32.LoadCursorW(None, ctypes.cast(32512, wintypes.LPCWSTR))
            wc.hbrBackground = ctypes.cast(6, wintypes.HBRUSH)  # COLOR_WINDOW + 1
            wc.lpszClassName = WINDOW_CLASS
            if not user32.RegisterClassW(ctypes.byref(wc)):
                if ctypes.get_last_error() not in (0, 1410):  # 1410 = already registered
                    return False
            width, height = card_size(1.0)
            self.hwnd = user32.CreateWindowExW(
                WS_EX_APPWINDOW | WS_EX_CONTROLPARENT,
                WINDOW_CLASS,
                WINDOW_TITLE,
                WS_POPUP | WS_CLIPCHILDREN,
                0, 0, width, height,
                None, None, instance, None,
            )
            if not self.hwnd:
                self.hwnd = None
                return False
            self.scale = self._current_scale()
            self._place()
            self._apply_region()
            self._create_controls()
            user32.ShowWindow(self.hwnd, SW_SHOW)
            user32.SetForegroundWindow(self.hwnd)
            built = True
            return built
        except Exception:  # noqa: BLE001 - no display means no UI, never no update
            self.hwnd = None
            return False
        finally:
            if not built and self._apartment:
                self._apartment = False
                _leave_com_apartment()

    @staticmethod
    def _dpi_awareness() -> None:
        try:
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == -4
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        except Exception:  # noqa: BLE001 - older Windows
            pass
        try:
            user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass

    def _current_scale(self) -> float:
        try:
            dpi = int(user32.GetDpiForWindow(self.hwnd)) or 96
        except Exception:  # noqa: BLE001
            dpi = 96
        return max(1.0, dpi / 96.0)

    def _place(self) -> None:
        width, height = card_size(self.scale)
        screen_w = user32.GetSystemMetrics(SM_CXSCREEN)
        screen_h = user32.GetSystemMetrics(SM_CYSCREEN)
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2)
        user32.SetWindowPos(
            self.hwnd, None, x, y, width, height, SWP_NOZORDER | SWP_NOACTIVATE
        )

    def _apply_region(self) -> None:
        width, height = card_size(self.scale)
        # Keep the clipped window region the same shape the card paints: the
        # region API also wants the corner ellipse diameter, not the radius.
        diameter = int(round(CORNER_RADIUS * self.scale)) * 2
        region = gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1,
                                          diameter, diameter)
        if region:
            user32.SetWindowRgn(self.hwnd, region, True)

    def _create_controls(self) -> None:
        instance = kernel32.GetModuleHandleW(None)
        for ident in (ID_PRIMARY, ID_SECONDARY):
            handle = user32.CreateWindowExW(
                0, "BUTTON", "",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW,
                0, 0, 10, 10, self.hwnd, ident, instance, None,
            )
            if not handle:
                continue
            previous = user32.SetWindowLongPtrW(
                handle, GWLP_WNDPROC,
                ctypes.cast(self._button_proc, ctypes.c_void_p),
            )
            _BUTTON_STATE[int(handle)] = {"old": previous, "hover": False}
            self._buttons[ident] = handle
        # Native static controls carry the two lines a screen reader must read.
        for ident in (ID_PHASE, ID_STATUS):
            style = WS_CHILD | WS_VISIBLE | SS_LEFT
            if ident == ID_PHASE:
                style |= SS_CENTERIMAGE
            handle = user32.CreateWindowExW(
                0, "STATIC", "", style,
                0, 0, 10, 10, self.hwnd, ident, instance, None,
            )
            if handle:
                self._statics[ident] = handle
        self._apply_fonts()
        self._place_statics()
        self._sync_text(announce=False)
        self._announced = self._announce_key()
        self._sync_buttons()

    def _apply_fonts(self) -> None:
        fonts = _Fonts.for_scale(self.scale)
        for ident, handle in self._statics.items():
            font = fonts.strong if ident == ID_PHASE else fonts.caption
            user32.SendMessageW(handle, WM_SETFONT, int(font or 0), 1)

    def _place_statics(self) -> None:
        if not self.hwnd:
            return
        frame = layout(self.view, self.scale)
        for ident, rect in ((ID_PHASE, frame.headline), (ID_STATUS, frame.status)):
            handle = self._statics.get(ident)
            if not handle:
                continue
            user32.SetWindowPos(
                handle, None, rect.x, rect.y, rect.w, rect.h,
                SWP_NOZORDER | SWP_NOACTIVATE,
            )

    def _sync_text(self, *, announce: bool = True) -> None:
        """Push the current phase and status into the native static controls."""

        if not self.hwnd:
            return
        wanted = {
            ID_PHASE: headline_text(self.view),
            ID_STATUS: status_text(self.view),
        }
        changed = False
        for ident, text in wanted.items():
            handle = self._statics.get(ident)
            if not handle:
                continue
            if self._text.get(ident) == text:
                continue
            self._text[ident] = text
            user32.SetWindowTextW(handle, text)
            changed = True
        if changed and announce:
            self._announce()

    def _announce_key(self) -> tuple:
        """What a screen reader should be told; progress only at quarter steps."""

        if self.view.busy:
            step = int(bar_fraction(self.view.done, self.view.total) * 4)
            return ("busy", headline_text(self.view), step)
        return ("done", headline_text(self.view), status_text(self.view))

    def _announce(self) -> None:
        """Tell assistive technology the visible status changed.

        Both static names are announced, plus a live-region change on the card so
        Narrator re-reads it. Measured progress moves the status text on every
        update, so a busy card announces only when the phase or its quarter step
        changes instead of interrupting the user dozens of times.
        """

        key = self._announce_key()
        if key == self._announced:
            return
        self._announced = key
        try:
            for ident in (ID_PHASE, ID_STATUS):
                handle = self._statics.get(ident)
                if handle:
                    user32.NotifyWinEvent(
                        EVENT_OBJECT_NAMECHANGE, handle, OBJID_CLIENT, CHILDID_SELF
                    )
            user32.NotifyWinEvent(
                EVENT_OBJECT_LIVEREGIONCHANGED, self.hwnd, OBJID_CLIENT, CHILDID_SELF
            )
        except Exception:  # noqa: BLE001 - announcements are best effort
            pass

    def _on_ctlcolor(self, hdc, control) -> int:
        """Theme the native static text with the card's own colours."""

        ident = 0
        for key, handle in self._statics.items():
            if int(handle) == int(control or 0):
                ident = key
                break
        if ident == ID_PHASE:
            color = (
                C_DANGER
                if self.view.outcome == OUTCOME_UNRESOLVED
                else C_TEXT
            )
        else:
            color = C_SECONDARY
        gdi32.SetTextColor(hdc, _rgb(color))
        gdi32.SetBkColor(hdc, _rgb(C_APP))
        if self._panel_brush is None:
            self._panel_brush = gdi32.CreateSolidBrush(_rgb(C_APP))
        return int(self._panel_brush or 0)

    def _sync_buttons(self) -> None:
        """Show, hide and place the owner-draw buttons for the current state."""

        if not self.hwnd:
            return
        frame = layout(self.view, self.scale)
        wanted = {ident: (rect, label) for rect, label, ident in frame.buttons}
        for ident, handle in self._buttons.items():
            entry = wanted.get(ident)
            if entry is None:
                user32.ShowWindow(handle, SW_HIDE)
                continue
            rect, label = entry
            user32.SetWindowTextW(handle, label)
            user32.SetWindowPos(
                handle, None, rect.x, rect.y, rect.w, rect.h,
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
        if not self.view.busy and ID_PRIMARY in wanted and ID_PRIMARY in self._buttons:
            user32.SetFocus(self._buttons[ID_PRIMARY])

    def destroy(self) -> None:
        if self.hwnd:
            for handle in self._buttons.values():
                _BUTTON_STATE.pop(int(handle), None)
            try:
                user32.DestroyWindow(self.hwnd)
            except Exception:  # noqa: BLE001
                pass
            # Free the themed brush only after the children can no longer paint.
            if self._panel_brush is not None:
                try:
                    gdi32.DeleteObject(self._panel_brush)
                except Exception:  # noqa: BLE001
                    pass
                self._panel_brush = None
            self.hwnd = None
        if self._apartment:
            # After the window and its children are gone, so no accessible
            # object is still marshaling when the apartment closes.
            self._apartment = False
            _leave_com_apartment()

    def preview(self, state: ViewState, seconds: float = 8.0) -> None:
        """Show one state briefly, for the accessibility evidence run."""

        if not self.hwnd:
            return
        self.view = state
        self._text.clear()
        self._announced = ()
        self._sync_text(announce=True)
        self._sync_buttons()
        self._update_marquee()
        user32.SetTimer(
            self.hwnd, TIMER_AUTOCLOSE, max(500, int(seconds * 1000)), None
        )
        user32.InvalidateRect(self.hwnd, None, False)

    # -- worker bridge -----------------------------------------------------
    def __call__(self, action: str, done: int, total: int) -> None:
        """Progress callback handed to the apply pipeline (worker thread)."""

        if not self.hwnd:
            return
        with self._lock:
            self._pending.append((str(action), int(done), int(total)))
        user32.PostMessageW(self.hwnd, WM_APP_PROGRESS, 0, 0)

    def finish(self, error: BaseException | None) -> None:
        """Worker side: record the terminal state and wake the UI thread."""

        with self._lock:
            self._finish = error
        if not self.hwnd:
            return
        user32.PostMessageW(self.hwnd, WM_APP_FINISHED, 0, 0)
        # The work is over: whatever happens in the card from here, it must not
        # keep the launcher alive. This is a backstop for a rendering bug.
        watchdog = threading.Timer(10.0, self._watchdog)
        watchdog.daemon = True
        self._watchdog_timer = watchdog
        watchdog.start()

    def _watchdog(self) -> None:
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_WATCHDOG, 0, 0)

    def _stop_watchdog(self) -> None:
        timer = getattr(self, "_watchdog_timer", None)
        if timer is not None:
            timer.cancel()
            self._watchdog_timer = None

    # -- messages ----------------------------------------------------------
    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            self._on_paint(hwnd)
            return 0
        if msg == WM_APP_PROGRESS:
            self._drain()
            return 0
        if msg == WM_APP_FINISHED:
            self._on_finished()
            return 0
        if msg == WM_APP_WATCHDOG:
            # Backstop: the work finished but the card never closed itself.
            if self.hwnd:
                user32.DestroyWindow(self.hwnd)
            return 0
        if msg == WM_TIMER:
            if wparam == TIMER_MARQUEE:
                self.view.marquee += 6
                user32.InvalidateRect(hwnd, None, False)
                return 0
            if wparam == TIMER_AUTOCLOSE:
                user32.KillTimer(hwnd, TIMER_AUTOCLOSE)
                user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DRAWITEM:
            self._on_drawitem(lparam)
            return 1
        if msg == WM_GETOBJECT:
            return self._on_getobject(hwnd, wparam, lparam)
        if msg == WM_CTLCOLORSTATIC:
            return self._on_ctlcolor(wparam, lparam)
        if msg == WM_COMMAND:
            self._on_command(int(wparam) & 0xFFFF)
            return 0
        if msg == WM_KEYDOWN:
            if not self.view.busy:
                if wparam == VK_ESCAPE:
                    user32.DestroyWindow(hwnd)
                    return 0
                if wparam == VK_RETURN:
                    self._on_command(ID_PRIMARY)
                    return 0
            return 0
        if msg == WM_CLOSE:
            if self.view.busy:
                # The swap is not cancellable: closing here would kill the
                # worker mid-transaction. Ignore until there is a terminal state.
                return 0
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DPICHANGED:
            self.scale = self._current_scale()
            rect = ctypes.cast(lparam, ctypes.POINTER(RECT)).contents  # type: ignore[arg-type]
            user32.SetWindowPos(
                hwnd, None, rect.left, rect.top,
                rect.right - rect.left, rect.bottom - rect.top,
                SWP_NOZORDER | SWP_NOACTIVATE,
            )
            self._apply_region()
            self._apply_fonts()
            self._place_statics()
            self._sync_buttons()
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_DESTROY:
            user32.KillTimer(hwnd, TIMER_MARQUEE)
            user32.KillTimer(hwnd, TIMER_AUTOCLOSE)
            self._stop_watchdog()
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _drain(self) -> None:
        with self._lock:
            pending = list(self._pending)
            self._pending.clear()
        if not pending:
            return
        action, done, total = pending[-1]
        if action and action != "preparing":
            self.view.phase_id = action
        self.view.done = done
        self.view.total = total
        if self.view.busy:
            self._update_marquee()
        self._sync_text()
        user32.InvalidateRect(self.hwnd, None, False)

    def _update_marquee(self) -> None:
        if bar_mode(self.view.total) == "indeterminate":
            user32.SetTimer(self.hwnd, TIMER_MARQUEE, 40, None)
        else:
            user32.KillTimer(self.hwnd, TIMER_MARQUEE)

    def _on_finished(self) -> None:
        try:
            with self._lock:
                error = self._finish
            self.view.outcome = (
                OUTCOME_SUCCESS if error is None else self._error_state(error)
            )
            self.view.relaunching = bool(error is not None and getattr(
                error, "previous_relaunched", False
            ))
            if error is not None:
                self.view.detail = detail_for(error)
            self.view.buttons = self._buttons_for(self.view.outcome)
            user32.KillTimer(self.hwnd, TIMER_MARQUEE)
            if self.view.outcome == OUTCOME_SUCCESS or self.view.relaunching:
                user32.SetTimer(self.hwnd, TIMER_AUTOCLOSE, 1100, None)
            self._sync_text()
            self._sync_buttons()
            user32.InvalidateRect(self.hwnd, None, False)
        except Exception:  # noqa: BLE001 - never wedge the launcher on a UI bug
            user32.DestroyWindow(self.hwnd)

    @staticmethod
    def _error_state(error: BaseException) -> str:
        state = str(getattr(error, "install_state", "") or "")
        return state if state in SAFE_FAILURES else OUTCOME_UNRESOLVED

    def _buttons_for(self, outcome: str) -> tuple[str, ...]:
        if outcome in SAFE_FAILURES:
            return () if self.view.relaunching else ("Open Clipper", "Close")
        if outcome == OUTCOME_UNRESOLVED:
            return ("Close",)
        return ()

    def _on_command(self, ident: int) -> None:
        if self.view.busy:
            return
        if ident == ID_SECONDARY:
            user32.DestroyWindow(self.hwnd)
            return
        if ident != ID_PRIMARY:
            return
        if self.view.outcome not in SAFE_FAILURES:
            user32.DestroyWindow(self.hwnd)
            return
        opened = False
        if self.reopen is not None:
            try:
                opened = bool(self.reopen())
            except Exception:  # noqa: BLE001 - the action must never crash the card
                opened = False
        if opened:
            self.view.relaunching = True
            self.view.buttons = ()
            self._sync_text()
            self._sync_buttons()
            user32.SetTimer(self.hwnd, TIMER_AUTOCLOSE, 900, None)
            user32.InvalidateRect(self.hwnd, None, False)
            return
        self.view.detail = "Clipper could not be opened. Open it from the Start menu."
        self._sync_text()
        user32.InvalidateRect(self.hwnd, None, False)

    def _on_getobject(self, hwnd, wparam, lparam):
        """Answer the accessibility object requests correctly.

        ``OBJID_CLIENT`` asks for the MSAA object for this window's client area.
        The card owns that area and hosts four stock controls inside it, so it
        must be an MSAA server: a standard accessible object for the client area
        is created and marshaled with ``LresultFromObject`` (see
        :func:`_std_accessible_lresult`). That object is what lets the
        accessibility framework resolve the card and its native children instead
        of flattening the whole window into provider-less panes.

        Every other object id belongs to the default provider and must reach
        ``DefWindowProc``. ``UiaRootObjectId`` in particular asks for a UI
        Automation provider, which this window does not implement; answering it
        with an MSAA pointer would claim an interface the framework cannot
        marshal.
        """

        if (int(lparam) & 0xFFFFFFFF) == (OBJID_CLIENT & 0xFFFFFFFF):
            return _std_accessible_lresult(hwnd, wparam)
        return user32.DefWindowProcW(hwnd, WM_GETOBJECT, wparam, lparam)

    def _on_drawitem(self, lparam) -> None:
        item = ctypes.cast(lparam, ctypes.POINTER(DRAWITEMSTRUCT)).contents
        ident = int(item.CtlID)
        label = ""
        for _rect, text, button_ident in layout(self.view, self.scale).buttons:
            if button_ident == ident:
                label = text
                break
        state = _BUTTON_STATE.get(int(item.hwndItem), {})
        frame = layout(self.view, self.scale)
        _draw_button(
            item.hDC,
            Rect(item.rcItem.left, item.rcItem.top,
                 item.rcItem.right - item.rcItem.left,
                 item.rcItem.bottom - item.rcItem.top),
            label,
            _Fonts.for_scale(self.scale),
            self.scale,
            primary=_is_primary(ident, frame),
            hover=bool(state.get("hover")),
            pressed=bool(item.itemState & ODS_SELECTED),
            focused=bool(item.itemState & ODS_FOCUS),
        )

    def _on_paint(self, hwnd) -> None:
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        if not hdc:
            return
        try:
            size = int(round(MARK * self.scale))
            if self._mark_size != size:
                self._mark = load_mark(size)
                self._mark_size = size
            paint(hdc, self.view, self.scale, mark=self._mark, text=False)
        finally:
            user32.EndPaint(hwnd, ctypes.byref(ps))

    # -- loop --------------------------------------------------------------
    def pump(self) -> None:
        if not self.hwnd:
            return
        message = MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if user32.IsDialogMessageW(self.hwnd, ctypes.byref(message)):
                continue
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))


def detail_for(error: BaseException) -> str:
    """Plain-language reason for the card; never a path, code or type name."""

    text = str(error or "").lower()
    winerror = getattr(error, "winerror", None)
    if winerror in (5, 32, 33) or "moved aside" in text:
        return "Windows was still using the install folder."
    if "did not exit" in text:
        return "Clipper was still running."
    if "transaction is active" in text:
        return "Another update was already running."
    if getattr(error, "install_state", "") in SAFE_FAILURES:
        return "The update stopped before it changed anything."
    return "The update could not be verified."


def run_apply_session(
    work: Callable[[Callable[[str, int, int], None] | None], dict],
    *,
    version: str = "",
    reopen: Callable[[], bool] | None = None,
) -> dict:
    """Run *work* behind the card and return its result.

    The window is created before the work starts, so the card is already on
    screen while the app is still closing. If no window can be created (no
    desktop, remote session, missing GDI), the work runs exactly as the headless
    path does: a display problem never blocks an update.
    """

    if not _IS_WINDOWS:
        # No native window on this platform: run exactly the headless path.
        return work(None)
    window = CardWindow(version=version, reopen=reopen)
    if not window.create():
        return work(None)

    outcome: dict = {}

    def runner() -> None:
        try:
            outcome["result"] = work(window)
        except BaseException as exc:  # noqa: BLE001 - handed to the UI thread
            outcome["error"] = exc
        finally:
            window.finish(outcome.get("error"))

    thread = threading.Thread(target=runner, name="clipper-apply", daemon=True)
    thread.start()
    try:
        window.pump()
    finally:
        # The worker owns the transaction: never leave it orphaned by returning
        # while a swap could still be in progress.
        thread.join()
        window.destroy()
    error = outcome.get("error")
    if error is not None:
        raise error
    return outcome.get("result") or {}


def main(argv: list[str] | None = None) -> int:
    """Evidence helpers: render the card states, or show one for a UIA read."""

    import argparse

    parser = argparse.ArgumentParser(prog="clipper.updater_ui")
    parser.add_argument("--capture", default="", help="output directory for PNGs")
    parser.add_argument("--preview", default="", help="show one state, then close")
    parser.add_argument("--seconds", type=float, default=8.0)
    parser.add_argument("--scales", default="1.0,1.5")
    parser.add_argument("--version", default="0.9.13")
    args = parser.parse_args(argv)
    if args.preview:
        scenarios = capture_scenarios(args.version)
        state = scenarios.get(args.preview)
        if state is None:
            parser.error(
                "unknown state; choose one of " + ", ".join(sorted(scenarios))
            )
        window = CardWindow(version=args.version)
        if not window.create():
            return 2
        try:
            window.preview(state, args.seconds)
            window.pump()
        finally:
            window.destroy()
        return 0
    if not args.capture:
        parser.error("one of --capture or --preview is required")
    scales = tuple(float(value) for value in args.scales.split(",") if value.strip())
    for path in capture(Path(args.capture), scales, args.version):
        print(path)
    return 0


if __name__ == "__main__":  # pragma: no cover - evidence entry
    raise SystemExit(main())
