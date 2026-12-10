"""Tests for the stable-launcher update card (src/clipper/updater_ui.py).

These cover the parts that decide what the card *says* and where it puts it:
phase copy, measured-versus-unmeasured bars, terminal copy, DPI layout, the
console-hide guard, the PNG evidence writer, and the no-display fallback. They
never create a window, so they run anywhere; the real card is reviewed from the
capture artifacts on a Windows host.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import zlib

import pytest

from clipper import updater_ui as ui

requires_windows = pytest.mark.skipif(
    os.name != "nt", reason="native window types are Windows-only"
)


# --------------------------------------------------------------------------- #
# Copy
# --------------------------------------------------------------------------- #
def test_every_reported_phase_has_copy() -> None:
    for phase in (
        "preparing",
        "waiting-for-clipper",
        "rechecking-update",
        "checking-install",
        "starting-install",
        "verify-base",
        "verify-staged",
        "swap",
        "verify-live",
        "install",
        "verifying-install",
        "starting-clipper",
    ):
        assert ui.phase_label(phase), phase


def test_install_phase_names_the_target_version() -> None:
    assert ui.phase_label("swap", "0.9.13") == "Installing Clipper 0.9.13"
    assert ui.phase_label("starting-install", "0.9.13") == "Installing Clipper 0.9.13"
    # Phases that are not "installing" never invent a version.
    assert "0.9.13" not in ui.phase_label("verify-staged", "0.9.13")


def test_unknown_phase_falls_back_to_the_neutral_phase() -> None:
    assert ui.phase_label("not-a-phase") == ui.PHASE_COPY["preparing"]


def test_terminal_text_distinguishes_safe_from_unresolved() -> None:
    success = ui.ViewState(outcome=ui.OUTCOME_SUCCESS)
    assert ui.headline_text(success) == "Clipper is up to date"
    assert "Starting Clipper" in ui.status_text(success)

    unchanged = ui.ViewState(outcome=ui.OUTCOME_UNCHANGED)
    assert ui.headline_text(unchanged) == "Couldn't install the update"
    status = ui.status_text(unchanged)
    assert "Nothing was changed." in status
    assert ui.KEEP_WORKING_HINT in status

    # A completed rollback is a restore, not a no-op: it must never borrow the
    # "Nothing was changed" wording.
    rolled_back = ui.ViewState(outcome=ui.OUTCOME_ROLLED_BACK)
    assert ui.headline_text(rolled_back) == ui.RESTORED
    rolled_status = ui.status_text(rolled_back)
    assert "Nothing was changed" not in rolled_status
    assert ui.RESTORED not in rolled_status  # already said in the headline
    assert ui.KEEP_WORKING_HINT in rolled_status

    relaunching = ui.ViewState(outcome=ui.OUTCOME_ROLLED_BACK, relaunching=True)
    assert "opening again" in ui.status_text(relaunching)
    assert "Nothing was changed" not in ui.status_text(relaunching)

    unresolved = ui.ViewState(outcome=ui.OUTCOME_UNRESOLVED)
    assert ui.headline_text(unresolved) == "The update needs repair"
    unresolved_status = ui.status_text(unresolved)
    # Never claims anything was unchanged when the tree is unknown.
    assert "Nothing was changed" not in unresolved_status
    # No in-card reopen action exists in this state, so the copy names the real
    # route instead of implying a button.
    assert "Windows Start menu" in unresolved_status
    assert "try repair" in unresolved_status


def test_busy_status_is_actionable_and_never_invents_progress() -> None:
    unmeasured = ui.ViewState(phase_id="verify-staged")
    assert ui.status_text(unmeasured) == ui.BUSY_HINT
    assert "%" not in ui.status_text(unmeasured)

    measured = ui.ViewState(phase_id="install", done=42, total=100)
    status = ui.status_text(measured)
    assert status.startswith("42% of this step.")
    # Measured progress still tells the user not to interfere.
    assert ui.BUSY_HINT in status


def test_reason_text_is_plain_and_never_mentions_a_path() -> None:
    class Boom(RuntimeError):
        pass

    locked = Boom("The install folder could not be moved aside; nothing was changed.")
    locked.winerror = 32
    assert "install folder" in ui.detail_for(locked)
    assert "C:" not in ui.detail_for(locked)

    running = Boom("Clipper did not exit; refusing to replace the install")
    assert "still running" in ui.detail_for(running)

    busy = Boom("another update transaction is active; refusing to apply")
    assert "already running" in ui.detail_for(busy)

    unresolved = Boom("the staged tree does not match the signed manifest")
    assert ui.detail_for(unresolved) == "The update could not be verified."


# --------------------------------------------------------------------------- #
# Bar honesty
# --------------------------------------------------------------------------- #
def test_bar_is_determinate_only_when_bytes_are_measured() -> None:
    assert ui.bar_mode(0) == "indeterminate"
    assert ui.bar_mode(1024) == "determinate"
    assert ui.percent_text(0, 0) == ""
    assert ui.percent_text(42, 100) == "42%"
    assert ui.percent_text(200, 100) == "100%"
    assert ui.bar_fraction(0, 0) == 0.0
    assert ui.bar_fraction(-5, 100) == 0.0


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 2.0])
def test_indeterminate_first_frame_shows_the_block(scale: float) -> None:
    """Regression: frame zero used to place the whole block outside the track."""

    state = ui.capture_scenarios()["working-indeterminate"]
    assert state.busy
    assert ui.bar_mode(state.total) == "indeterminate"
    frame = ui.layout(state, scale)
    block = ui._marquee_block(frame, state.marquee, scale)
    assert block is not None, scale
    # The still frame starts flush with the track and stays inside it.
    assert block.x == frame.bar.x
    assert block.right <= frame.bar.right
    assert (block.y, block.h) == (frame.bar.y, frame.bar.h)
    assert block.w >= int(round(frame.bar.w * 0.3)) - 1


def test_indeterminate_block_travels_and_wraps_inside_the_bar() -> None:
    frame = ui.layout(ui.capture_scenarios()["working-indeterminate"], 1.0)
    start = ui._marquee_block(frame, 0, 1.0)
    step = ui._marquee_block(frame, 40, 1.0)
    assert step.x == start.x + 40
    # Once it has left the track there is a gap, then it restarts inside it.
    assert ui._marquee_block(frame, frame.bar.w, 1.0) is None
    assert ui._marquee_block(frame, frame.bar.w + start.w, 1.0) == start
    for offset in range(0, frame.bar.w + start.w + 40, 7):
        rect = ui._marquee_block(frame, offset, 1.0)
        if rect is not None:
            assert frame.bar.x <= rect.x and rect.right <= frame.bar.right


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 2.0])
def test_working_layout_stays_inside_the_card(scale: float) -> None:
    state = ui.ViewState(phase_id="install", version="0.9.13", done=42, total=100)
    frame = ui.layout(state, scale)
    width, height = ui.card_size(scale)
    assert (frame.width, frame.height) == (width, height)
    assert frame.buttons == ()
    for rect in (frame.mark, frame.wordmark, frame.version, frame.headline,
                 frame.bar, frame.status):
        assert 0 <= rect.x and rect.right <= frame.width, (scale, rect)
        assert 0 <= rect.y and rect.bottom <= frame.height, (scale, rect)
    # The phase owns the full text width, so long copy is never squeezed.
    assert frame.headline.right == frame.width - frame.pad
    assert frame.status.y > frame.bar.bottom


@pytest.mark.parametrize("scale", [1.0, 1.5])
def test_terminal_layout_keeps_buttons_inside_and_ordered(scale: float) -> None:
    state = ui.ViewState(
        outcome=ui.OUTCOME_UNCHANGED,
        buttons=("Open Clipper", "Close"),
    )
    frame = ui.layout(state, scale)
    assert [label for _rect, label, _ident in frame.buttons] == [
        "Open Clipper",
        "Close",
    ]
    primary, secondary = frame.buttons[0][0], frame.buttons[1][0]
    # Primary is the right-most action and every button clears the bottom edge.
    assert primary.right <= frame.width - frame.pad
    assert primary.x > secondary.x
    assert secondary.right <= primary.x
    for rect, _label, _ident in frame.buttons:
        assert rect.bottom <= frame.height
        assert rect.y >= frame.status.bottom


def test_single_action_is_not_styled_as_the_accent_primary() -> None:
    one = ui.layout(ui.ViewState(outcome=ui.OUTCOME_UNRESOLVED, buttons=("Close",)))
    assert ui._is_primary(ui.ID_PRIMARY, one) is False
    two = ui.layout(
        ui.ViewState(outcome=ui.OUTCOME_UNCHANGED, buttons=("Open Clipper", "Close"))
    )
    assert ui._is_primary(ui.ID_PRIMARY, two) is True
    assert ui._is_primary(ui.ID_SECONDARY, two) is False


def test_layout_emits_the_real_child_control_ids() -> None:
    """A separate index here would not match the created BUTTON ids."""

    frame = ui.layout(
        ui.ViewState(outcome=ui.OUTCOME_UNCHANGED, buttons=("Open Clipper", "Close"))
    )
    assert [ident for _rect, _label, ident in frame.buttons] == [
        ui.ID_PRIMARY,
        ui.ID_SECONDARY,
    ]
    single = ui.layout(ui.ViewState(outcome=ui.OUTCOME_UNRESOLVED, buttons=("Close",)))
    assert [ident for _rect, _label, ident in single.buttons] == [ui.ID_PRIMARY]


@requires_windows
def test_sync_buttons_shows_the_controls_layout_named(monkeypatch) -> None:
    """Regression: layout ids and the real control ids must be the same values."""

    window = object.__new__(ui.CardWindow)
    window.hwnd = 1
    window.scale = 1.0
    window.view = ui.ViewState(
        outcome=ui.OUTCOME_UNCHANGED, buttons=("Open Clipper", "Close")
    )
    window._buttons = {ui.ID_PRIMARY: 1011, ui.ID_SECONDARY: 1012}
    texts: list[tuple[int, str]] = []
    positions: list[tuple] = []
    hidden: list[int] = []
    monkeypatch.setattr(
        ui.user32, "SetWindowTextW", lambda handle, text: texts.append((handle, text)) or 1
    )
    monkeypatch.setattr(
        ui.user32, "SetWindowPos", lambda *args: positions.append(args) or 1
    )
    monkeypatch.setattr(
        ui.user32, "ShowWindow", lambda handle, cmd: hidden.append(handle) or 1
    )
    monkeypatch.setattr(ui.user32, "SetFocus", lambda handle: 0)

    window._sync_buttons()

    assert dict(texts) == {1011: "Open Clipper", 1012: "Close"}
    assert {args[0] for args in positions} == {1011, 1012}
    # Nothing is hidden: both actions are really on screen.
    assert hidden == []


def test_terminal_layout_has_no_bar_but_keeps_the_status_line() -> None:
    state = ui.ViewState(outcome=ui.OUTCOME_UNRESOLVED, done=40, total=100)
    frame = ui.layout(state)
    # The painter draws the bar only while busy; the status line sits below it.
    assert not state.busy
    assert frame.status.y > frame.bar.bottom
    assert frame.status.bottom <= frame.height


# --------------------------------------------------------------------------- #
# Long copy at the supported scales
# --------------------------------------------------------------------------- #
# Conservative width estimate for the shipped Inter sizes: 0.58 em for the
# 15 px phase line, 0.52 em for the 12 px status line. A string that fits by
# this estimate fits in the real render at the same scale.
def _estimate(text: str, px: float, scale: float) -> float:
    return len(text) * px * 0.58 * scale


@pytest.mark.parametrize("scale", [1.0, 1.5])
def test_every_shipped_phase_fits_the_headline(scale: float) -> None:
    frame = ui.layout(ui.ViewState(phase_id="install"), scale)
    for phase_id in ui.PHASE_COPY:
        label = ui.phase_label(phase_id, "0.9.13")
        assert _estimate(label, 15, scale) <= frame.headline.w, (scale, label)


@pytest.mark.parametrize("scale", [1.0, 1.5])
def test_terminal_status_fits_the_reserved_band(scale: float) -> None:
    cases = [
        ui.ViewState(outcome=ui.OUTCOME_SUCCESS),
        ui.ViewState(
            outcome=ui.OUTCOME_UNCHANGED,
            detail="Windows was still using the install folder.",
            buttons=("Open Clipper", "Close"),
        ),
        ui.ViewState(
            outcome=ui.OUTCOME_UNCHANGED,
            detail="Clipper was still running.",
            relaunching=True,
        ),
        ui.ViewState(
            outcome=ui.OUTCOME_ROLLED_BACK,
            detail="The update stopped before it changed anything.",
            buttons=("Open Clipper", "Close"),
        ),
        ui.ViewState(
            outcome=ui.OUTCOME_ROLLED_BACK,
            detail="Clipper was still running.",
            relaunching=True,
        ),
        ui.ViewState(
            outcome=ui.OUTCOME_UNRESOLVED,
            detail="The installed files no longer match the last verified release.",
            buttons=("Close",),
        ),
        ui.ViewState(phase_id="install", done=42, total=100),
    ]
    for state in cases:
        frame = ui.layout(state, scale)
        text = ui.status_text(state)
        line_height = 16 * scale
        per_line = frame.status.w / (12 * 0.52 * scale)
        lines = max(1, -(-len(text) // int(per_line)))
        # The worst unresolved copy uses all three reserved lines; nothing
        # shipped may need a fourth.
        assert lines <= 3, (scale, text, lines)
        assert lines * line_height <= frame.status.h + 1, (scale, text, lines)


# --------------------------------------------------------------------------- #
# Console guard
# --------------------------------------------------------------------------- #
def test_console_is_hidden_only_when_exclusively_owned() -> None:
    assert ui._console_is_ours(1, True) is True
    assert ui._console_is_ours(2, True) is False
    assert ui._console_is_ours(0, False) is False
    assert ui._console_is_ours(1, False) is False


# --------------------------------------------------------------------------- #
# Evidence writer
# --------------------------------------------------------------------------- #
def test_png_writer_encodes_the_exact_pixels(tmp_path) -> None:
    rgba = bytes([
        255, 0, 0, 255,
        0, 255, 0, 255,
        0, 0, 255, 255,
        255, 255, 255, 0,
    ])
    path = tmp_path / "card.png"
    ui._write_png(path, 2, 2, rgba)
    data = path.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", data[16:24])
    assert (width, height) == (2, 2)
    start = data.index(b"IDAT") + 4
    length = struct.unpack(">I", data[start - 8 : start - 4])[0]
    raw = zlib.decompress(data[start : start + length])
    assert raw == b"\x00" + rgba[:8] + b"\x00" + rgba[8:]


def test_corner_mask_rounds_only_the_corners() -> None:
    mask = ui._corner_mask(20, 20, 4)
    assert mask[0] == 0                      # top-left corner
    assert mask[19] == 0                     # top-right corner
    assert mask[10 * 20 + 10] == 255         # centre
    assert mask[10 * 20 + 0] == 255          # mid-left edge


# --------------------------------------------------------------------------- #
# Session fallback
# --------------------------------------------------------------------------- #
def test_session_runs_headless_when_no_window_can_be_created(monkeypatch) -> None:
    seen: list = []

    def work(progress):
        seen.append(progress)
        return {"applied": True}

    monkeypatch.setattr(ui.CardWindow, "create", lambda self: False)
    result = ui.run_apply_session(work, version="9.9.9")
    assert result == {"applied": True}
    # No progress object is handed out when there is no card to report to.
    assert seen == [None]


# --------------------------------------------------------------------------- #
# Accessibility contract: native static names + change announcements
# --------------------------------------------------------------------------- #
def _fake_window(monkeypatch):
    """A CardWindow-like object with no HWND whose names and events are recorded."""

    window = object.__new__(ui.CardWindow)
    written: list[tuple[int, str]] = []
    events: list[tuple] = []
    # No window and no native objects: the sync path only needs handles and the
    # two calls it makes into user32.
    window.hwnd = 1
    window._statics = {ui.ID_PHASE: 11, ui.ID_STATUS: 12}
    window._text = {}
    window._announced = ()
    monkeypatch.setattr(
        ui.user32, "SetWindowTextW", lambda handle, text: written.append((handle, text)) or 1
    )
    monkeypatch.setattr(ui.user32, "NotifyWinEvent", lambda *args: events.append(args))
    return window, written, events


@requires_windows
def test_phase_and_status_are_native_static_names(monkeypatch) -> None:
    window, written, events = _fake_window(monkeypatch)
    window.view = ui.ViewState(
        phase_id="swap", version="0.9.13", done=42, total=100
    )
    window._sync_text()

    # Exactly the two native controls carry the visible text a screen reader needs.
    assert written == [
        (11, "Installing Clipper 0.9.13"),
        (12, ui.status_text(window.view)),
    ]
    # The measured percentage is part of the announced status, not a painted extra.
    assert written[1][1].startswith("42% of this step.")
    names = [args for args in events if args[0] == ui.EVENT_OBJECT_NAMECHANGE]
    assert len(names) == 2
    assert any(args[0] == ui.EVENT_OBJECT_LIVEREGIONCHANGED for args in events)


@requires_windows
def test_terminal_status_is_announced_with_its_reason(monkeypatch) -> None:
    window, written, events = _fake_window(monkeypatch)
    window.view = ui.ViewState(
        outcome=ui.OUTCOME_UNRESOLVED,
        detail="The installed files no longer match the last verified release.",
        buttons=("Close",),
    )
    window._sync_text()
    assert written[0][1] == "The update needs repair"
    assert "no longer match" in written[1][1]
    assert ui.REPAIR_HINT in written[1][1]
    assert any(args[0] == ui.EVENT_OBJECT_NAMECHANGE for args in events)


@requires_windows
def test_progress_announcements_are_quarter_stepped(monkeypatch) -> None:
    window, _written, events = _fake_window(monkeypatch)
    # The announce key is derived from the model, so the fixture needs a starting
    # view. It is a different phase, so the first sync counts as the one phase
    # change rather than as progress.
    window.view = ui.ViewState(phase_id="preparing", done=0, total=100)
    window._announced = window._announce_key()
    for done in (1, 5, 24, 26, 49, 51, 99, 100):
        window.view = ui.ViewState(phase_id="verify-staged", done=done, total=100)
        window._sync_text()
    live = [args for args in events if args[0] == ui.EVENT_OBJECT_LIVEREGIONCHANGED]
    # One phase change plus the 25/50/75/100 quarter steps: eight percentage
    # updates must not mean eight interruptions.
    assert len(live) == 5


# --------------------------------------------------------------------------- #
# Accessibility contract: the card is an MSAA server
# --------------------------------------------------------------------------- #
@requires_windows
def test_an_ole_apartment_is_entered_and_balanced(monkeypatch) -> None:
    """Accessible objects are marshaled with LresultFromObject, which needs STA."""

    calls: list[str] = []
    monkeypatch.setattr(
        ui.ole32, "OleInitialize", lambda reserved: calls.append("enter") or ui.S_OK
    )
    monkeypatch.setattr(ui.ole32, "OleUninitialize", lambda: calls.append("leave"))
    assert ui._enter_com_apartment() is True
    ui._leave_com_apartment()
    assert calls == ["enter", "leave"]


@requires_windows
def test_an_existing_apartment_is_also_balanced(monkeypatch) -> None:
    """S_FALSE means the thread already had an apartment; the call still counts."""

    monkeypatch.setattr(ui.ole32, "OleInitialize", lambda reserved: ui.S_FALSE)
    assert ui._enter_com_apartment() is True


@requires_windows
def test_a_refused_apartment_is_not_balanced(monkeypatch) -> None:
    # RPC_E_CHANGED_MODE: the thread was already a different apartment, so this
    # call failed and must not be matched by OleUninitialize.
    monkeypatch.setattr(ui.ole32, "OleInitialize", lambda reserved: -2147417850)
    assert ui._enter_com_apartment() is False


@requires_windows
def test_a_card_without_a_window_gives_the_apartment_back(monkeypatch) -> None:
    events: list[str] = []
    monkeypatch.setattr(
        ui, "_enter_com_apartment", lambda: events.append("enter") or True
    )
    monkeypatch.setattr(ui, "_leave_com_apartment", lambda: events.append("leave"))
    monkeypatch.setattr(ui.CardWindow, "_dpi_awareness", staticmethod(lambda: None))
    monkeypatch.setattr(ui.kernel32, "GetModuleHandleW", lambda *args: 1)
    monkeypatch.setattr(ui.user32, "LoadCursorW", lambda *args: 1)
    monkeypatch.setattr(ui.user32, "RegisterClassW", lambda *args: 1)
    monkeypatch.setattr(ui.user32, "CreateWindowExW", lambda *args: 0)

    window = ui.CardWindow(version="0.9.13")
    assert window.create() is False
    assert window.hwnd is None
    assert window._apartment is False
    assert events == ["enter", "leave"]


@requires_windows
def test_destroy_gives_the_apartment_back_once(monkeypatch) -> None:
    events: list[str] = []
    monkeypatch.setattr(ui, "_leave_com_apartment", lambda: events.append("leave"))
    monkeypatch.setattr(ui.user32, "DestroyWindow", lambda hwnd: 1)

    window = object.__new__(ui.CardWindow)
    window.hwnd = 7
    window._buttons = {}
    window._panel_brush = None
    window._apartment = True
    window.destroy()
    window.destroy()

    assert events == ["leave"]
    assert window.hwnd is None


@requires_windows
def test_wm_getobject_answers_objid_client_with_a_marshaled_object(monkeypatch) -> None:
    """OBJID_CLIENT is answered with a marshaled IAccessible, never with zero."""

    deferred: list[tuple] = []
    monkeypatch.setattr(
        ui.user32, "DefWindowProcW", lambda *args: deferred.append(args) or 77
    )
    asked: list[tuple] = []
    monkeypatch.setattr(
        ui,
        "_std_accessible_lresult",
        lambda hwnd, wparam: asked.append((hwnd, wparam)) or 0x55,
    )
    window = object.__new__(ui.CardWindow)

    assert window._on_getobject(5, 9, ui.OBJID_CLIENT) == 0x55
    assert asked == [(5, 9)]
    assert deferred == []
    # Every other object id belongs to the default provider, never to this
    # window: returning non-zero would claim an unmarshalable interface.
    assert window._on_getobject(5, 9, -25) == 77  # UiaRootObjectId
    assert deferred == [(5, ui.WM_GETOBJECT, 9, -25)]


@requires_windows
def test_the_client_object_is_marshaled_and_its_own_reference_released(
    monkeypatch,
) -> None:
    created: list[tuple] = []
    released: list[int] = []

    def fake_create(hwnd, id_object, riid, out):
        created.append((hwnd, id_object))
        ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0] = 0x1234
        return ui.S_OK

    monkeypatch.setattr(ui.oleacc, "CreateStdAccessibleObject", fake_create)
    monkeypatch.setattr(
        ui.oleacc, "LresultFromObject", lambda riid, wparam, sample: 0x77
    )
    monkeypatch.setattr(
        ui, "_release_com", lambda sample: released.append(sample.value)
    )

    assert ui._std_accessible_lresult(5, 9) == 0x77
    # The standard object is created for the client area of the message's hwnd.
    assert created == [(5, ui.OBJID_CLIENT)]
    # LresultFromObject owns the references it marshals; the card drops the one
    # CreateStdAccessibleObject gave it, exactly once.
    assert released == [0x1234]


@requires_windows
def test_an_accessible_object_that_cannot_be_created_answers_zero(monkeypatch) -> None:
    released: list[int] = []
    monkeypatch.setattr(
        ui.oleacc, "CreateStdAccessibleObject", lambda *args: -2147467259
    )
    monkeypatch.setattr(
        ui.oleacc, "LresultFromObject", lambda *args: pytest.fail("must not marshal")
    )
    monkeypatch.setattr(ui, "_release_com", lambda sample: released.append(sample))

    assert ui._std_accessible_lresult(5, 9) == 0
    assert released == []


@requires_windows
def test_an_unmarshalable_object_releases_and_answers_zero(monkeypatch) -> None:
    """A failed handoff must not leak the object or return an HRESULT as LRESULT."""

    released: list[int] = []

    def fake_create(hwnd, id_object, riid, out):
        ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0] = 0x99
        return ui.S_OK

    monkeypatch.setattr(ui.oleacc, "CreateStdAccessibleObject", fake_create)
    monkeypatch.setattr(ui.oleacc, "LresultFromObject", lambda *args: -2147467259)
    monkeypatch.setattr(
        ui, "_release_com", lambda sample: released.append(sample.value)
    )

    assert ui._std_accessible_lresult(5, 9) == 0
    assert released == [0x99]


class _VARIANT(ctypes.Structure):
    """VT_I4 variant naming an MSAA child; the default is CHILDID_SELF.

    Windows-only layout (24 bytes on x64: 8-byte header plus the value union),
    used only by the MSAA contract test below.
    """

    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("reserved1", ctypes.c_ushort),
        ("reserved2", ctypes.c_ushort),
        ("reserved3", ctypes.c_ushort),
        ("value", ctypes.c_longlong),
        ("padding", ctypes.c_int64),
    ]

    def __init__(self, child: int = 0) -> None:
        super().__init__()
        self.vt = 3  # VT_I4
        self.value = child


@requires_windows
def test_oleacc_refuses_an_invalid_window() -> None:
    # Real oleacc, no window created: the documented failure path is a clean
    # zero, which leaves the framework's own fallback in place.
    assert ui._std_accessible_lresult(0, 0) == 0


@requires_windows
def test_the_card_object_exposes_its_native_children_and_their_roles() -> None:
    """The standard object is a real MSAA server, not an opaque client area.

    The card's contract with assistive technology is: ``OBJID_CLIENT`` resolves to
    a client role whose child count is the native children, and each child
    resolves on its own to a pushbutton or static-text role (the roles UIA maps
    to Button/Text). This rebuilds that exact window shape off-screen, so it
    proves the contract without a visible window and without a UIA dependency.
    """

    user32 = ui.user32
    instance = ui.kernel32.GetModuleHandleW(None)
    proc = ui.WNDPROC(lambda hwnd, msg, wparam, lparam: user32.DefWindowProcW(
        hwnd, msg, wparam, lparam
    ))
    wc = ui.WNDCLASSW()
    wc.lpfnWndProc = proc
    wc.hInstance = instance
    wc.lpszClassName = "ClipperUpdaterCardMsaaTest"
    user32.RegisterClassW(ctypes.byref(wc))
    parent = user32.CreateWindowExW(
        0x00010000, "ClipperUpdaterCardMsaaTest", "Clipper update", 0x80000000,
        0, 0, 384, 192, None, None, instance, None,
    )
    if not parent:
        pytest.skip("no usable desktop for a hidden window")
    button = user32.CreateWindowExW(
        0, "BUTTON", "Open Clipper", 0x5001000B, 0, 0, 118, 30,
        parent, ui.ID_PRIMARY, instance, None,
    )
    static = user32.CreateWindowExW(
        0, "STATIC", ui.PHASE_COPY["preparing"], 0x50000000, 0, 0, 344, 22,
        parent, ui.ID_PHASE, instance, None,
    )
    # IAccessible inherits IDispatch, so the three IDispatch slots come before
    # get_accParent (7), get_accChildCount (8), get_accName (10), get_accRole (13).
    child_count = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_long)
    )
    get_name = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, _VARIANT, ctypes.POINTER(ctypes.c_void_p)
    )
    get_role = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, _VARIANT, ctypes.POINTER(_VARIANT)
    )
    oleaut32 = ctypes.WinDLL("oleaut32")
    oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]

    def facts(hwnd):
        pointer = ctypes.c_void_p()
        created = ui.oleacc.CreateStdAccessibleObject(
            hwnd, ui.OBJID_CLIENT,
            ctypes.byref(ui.IID_IACCESSIBLE), ctypes.byref(pointer),
        )
        if created != ui.S_OK or not pointer.value:
            return None
        try:
            vtable = ctypes.cast(
                pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
            ).contents
            count = ctypes.c_long(-1)
            child_count(vtable[8])(pointer, ctypes.byref(count))
            name = ctypes.c_void_p()
            get_name(vtable[10])(pointer, _VARIANT(), ctypes.byref(name))
            role = _VARIANT()
            get_role(vtable[13])(pointer, _VARIANT(), ctypes.byref(role))
            text = ctypes.wstring_at(name.value) if name.value else ""
            if name.value:
                oleaut32.SysFreeString(name)
            return count.value, role.value, text
        finally:
            ui._release_com(pointer)

    try:
        assert ui._enter_com_apartment() is True
        assert ui._std_accessible_lresult(parent, 0) > 0
        client = facts(parent)
        assert client is not None
        # ROLE_SYSTEM_CLIENT (10) with the two native children as MSAA children:
        # this is what keeps the buttons and copy lines in the tree.
        assert client == (2, 10, "Clipper update")
        button_facts = facts(button)
        # ROLE_SYSTEM_PUSHBUTTON (43) and the button's own label.
        assert button_facts == (0, 43, "Open Clipper")
        # ROLE_SYSTEM_STATICTEXT (41): the headline copy is a real text element.
        assert facts(static) == (0, 41, ui.PHASE_COPY["preparing"])
    finally:
        for hwnd in (static, button, parent):
            if hwnd:
                user32.DestroyWindow(hwnd)
        ui._leave_com_apartment()


@requires_windows
def test_the_window_proc_routes_wm_getobject_to_its_hook(monkeypatch) -> None:
    window = object.__new__(ui.CardWindow)
    seen: list[tuple] = []
    monkeypatch.setattr(window, "_on_getobject", lambda *args: seen.append(args) or 0)

    assert window._wndproc(5, ui.WM_GETOBJECT, 9, ui.OBJID_CLIENT) == 0
    assert seen == [(5, 9, ui.OBJID_CLIENT)]


# --------------------------------------------------------------------------- #
# Contrast: the exact pairs the card paints (WCAG 2.x formula)
# --------------------------------------------------------------------------- #
def _channel(value: int) -> float:
    channel = value / 255
    return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4


def _luminance(color: int) -> float:
    return (
        0.2126 * _channel((color >> 16) & 0xFF)
        + 0.7152 * _channel((color >> 8) & 0xFF)
        + 0.0722 * _channel(color & 0xFF)
    )


def _contrast(a: int, b: int) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_primary_label_meets_4_5_on_every_filled_state() -> None:
    for fill in (ui.C_ACCENT, ui.C_ACCENT_HOVER, ui.C_ACCENT_PRESSED):
        assert _contrast(ui.C_ON_ACCENT, fill) >= 4.5, fill
    # The shipped light text would not clear 4.5 on the accent; that is why the
    # filled-button label token is dark.
    assert _contrast(ui.C_TEXT, ui.C_ACCENT) < 4.5


def test_secondary_label_meets_4_5_on_every_fill() -> None:
    for fill in (ui.C_SURFACE, ui.C_SURFACE_HOVER, ui.C_INSET):
        assert _contrast(ui.C_TEXT, fill) >= 4.5, fill


def test_focus_ring_meets_3_against_its_own_background() -> None:
    for fill in (ui.C_ACCENT, ui.C_ACCENT_HOVER, ui.C_ACCENT_PRESSED):
        assert _contrast(ui.C_FOCUS_ON_ACCENT, fill) >= 3, fill
    for fill in (ui.C_SURFACE, ui.C_SURFACE_HOVER, ui.C_INSET):
        assert _contrast(ui.C_FOCUS_ON_SURFACE, fill) >= 3, fill


def test_secondary_boundary_meets_3_against_fill_and_card() -> None:
    for background in (ui.C_SURFACE, ui.C_SURFACE_HOVER, ui.C_INSET, ui.C_APP):
        assert _contrast(ui.C_CONTROL_BORDER, background) >= 3, background
    # The divider token used before was below 3 as a control boundary.
    assert _contrast(ui.C_LINE, ui.C_SURFACE) < 3


def test_draw_button_paints_the_pairs_these_tests_measure() -> None:
    import inspect

    source = inspect.getsource(ui._draw_button)
    for token in (
        "C_ON_ACCENT",
        "C_ACCENT_HOVER",
        "C_ACCENT_PRESSED",
        "C_CONTROL_BORDER",
        "C_FOCUS_ON_ACCENT",
        "C_FOCUS_ON_SURFACE",
    ):
        assert token in source, token


# --------------------------------------------------------------------------- #
# Hosted regressions: hosted run 48470777473 (undefined style, empty fills)
# --------------------------------------------------------------------------- #
@requires_windows
def test_fill_round_paints_with_a_null_pen_not_a_null_brush(monkeypatch) -> None:
    """A fill must clear the *pen*; clearing the brush paints nothing at all."""

    brush, null_pen, old_brush, old_pen = 501, ui.NULL_PEN, 601, 602
    calls: list[tuple] = []
    requested: list[int] = []

    def stock_object(index):
        requested.append(index)
        return null_pen if index == ui.NULL_PEN else 0

    def select(_hdc, obj):
        calls.append(("select", obj))
        return old_brush if obj == brush else old_pen

    monkeypatch.setattr(ui.gdi32, "CreateSolidBrush", lambda _color: brush)
    monkeypatch.setattr(ui.gdi32, "GetStockObject", stock_object)
    monkeypatch.setattr(ui.gdi32, "SelectObject", select)
    monkeypatch.setattr(
        ui.gdi32, "RoundRect", lambda *args: calls.append(("round",)) or 1
    )
    monkeypatch.setattr(
        ui.gdi32, "DeleteObject", lambda obj: calls.append(("delete", obj)) or 1
    )

    ui._fill_round(1, ui.Rect(0, 0, 10, 10), ui.C_ACCENT, 4)

    # Only a NULL_PEN is asked for; the brush slot keeps the solid fill.
    assert requested == [ui.NULL_PEN]
    selected = [call[1] for call in calls if call[0] == "select"]
    assert selected == [brush, null_pen, old_pen, old_brush]
    # The shape is drawn between selecting the brush and releasing it.
    assert calls.index(("round",)) > calls.index(("select", brush))
    assert calls.index(("delete", brush)) > calls.index(("select", old_brush))


@requires_windows
def test_static_controls_are_created_visible(monkeypatch) -> None:
    """Regression: ``CardWindow.create`` raised NameError on ``WS_VISIBLE``."""

    created: list[tuple[str, int, int]] = []
    stubs = {
        "SetWindowLongPtrW": lambda *args: 0,
        "SendMessageW": lambda *args: 0,
        "SetWindowPos": lambda *args: 1,
        "SetWindowTextW": lambda *args: 1,
        "ShowWindow": lambda *args: 1,
        "SetFocus": lambda *args: 0,
        "NotifyWinEvent": lambda *args: None,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(ui.user32, name, stub)

    def create_window(*args):
        _ex, cls, _text, style, _x, _y, _w, _h, _parent, ident, _inst, _param = args
        created.append((cls, style, int(ident)))
        return 900 + len(created)

    monkeypatch.setattr(ui.user32, "CreateWindowExW", create_window)
    monkeypatch.setattr(
        ui._Fonts,
        "for_scale",
        classmethod(lambda cls, scale: type("Fonts", (), {"strong": 0, "caption": 0})()),
    )

    window = ui.CardWindow(version="0.9.13")
    window.hwnd = 1
    window.scale = 1.0
    window.view = ui.ViewState(
        phase_id="start", version="0.9.13", done=40, total=100
    )
    try:
        window._create_controls()
    finally:
        for handle in window._buttons.values():
            ui._BUTTON_STATE.pop(int(handle), None)

    statics = [entry for entry in created if entry[0] == "STATIC"]
    assert [ident for _cls, _style, ident in statics] == [ui.ID_PHASE, ui.ID_STATUS]
    for _cls, style, _ident in statics:
        assert style & ui.WS_CHILD
        assert style & ui.WS_VISIBLE
    phase_style, status_style = statics[0][1], statics[1][1]
    assert phase_style & ui.SS_CENTERIMAGE
    assert not status_style & ui.SS_CENTERIMAGE
    buttons = [entry for entry in created if entry[0] == "BUTTON"]
    assert len(buttons) == 2
    for _cls, style, _ident in buttons:
        assert style & ui.WS_CHILD
        # A control that belongs on screen is created visible, like the statics.
        assert style & ui.WS_VISIBLE
        assert style & ui.WS_TABSTOP
        assert style & ui.BS_OWNERDRAW


# --------------------------------------------------------------------------- #
# Hosted regression: run 48472847026 (empty indeterminate still frame, and a
# UI Automation tree that exposed no Button/Text despite the native controls)
# --------------------------------------------------------------------------- #
@requires_windows
def test_indeterminate_capture_paints_the_block() -> None:
    """The hosted fill gate counts accent pixels; frame zero must have them."""

    state = ui.capture_scenarios()["working-indeterminate"]
    width, height, rgba = ui.render_state(state, 1.0)
    assert (width, height) == ui.card_size(1.0)
    frame = ui.layout(state, 1.0)
    accent = 0
    for y in range(frame.bar.y, frame.bar.bottom):
        for x in range(frame.bar.x, frame.bar.right):
            index = (y * width + x) * 4
            if tuple(rgba[index : index + 3]) == (0x2F, 0x9B, 0xFF):
                accent += 1
    assert accent >= 200


# --------------------------------------------------------------------------- #
# Focused visual corrections (review of run 48480414422)
# --------------------------------------------------------------------------- #
def test_restored_headline_has_no_trailing_period() -> None:
    """§13 prints the headline exactly as `Your previous version was restored`."""

    assert ui.RESTORED == "Your previous version was restored"
    assert not ui.RESTORED.endswith(".")
    assert ui.headline_text(ui.ViewState(outcome=ui.OUTCOME_ROLLED_BACK)) == ui.RESTORED


@requires_windows
def test_source_mark_is_the_shipped_icon_not_the_interpreter(monkeypatch) -> None:
    """Started from source the module is python.exe; its icon must never be used."""

    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    shipped = object()  # a path that _mark_source found
    monkeypatch.setattr(ui, "_mark_source", lambda: shipped)
    module_handles: list = []
    monkeypatch.setattr(
        ui.kernel32, "GetModuleHandleW", lambda name: module_handles.append(name) or 1
    )
    loads: list[tuple] = []
    monkeypatch.setattr(
        ui.user32,
        "LoadImageW",
        lambda hinst, name, kind, w, h, flags: (
            loads.append((hinst, name, w, h)) or 4242
        ),
    )

    assert ui.load_mark(26) == 4242
    # The mark came from the shipped file, never from the process image.
    assert module_handles == []
    assert loads == [(None, str(shipped), 26, 26)]


@requires_windows
def test_a_source_mark_never_falls_back_to_the_interpreter_icon(monkeypatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(ui, "_mark_source", lambda: None)
    monkeypatch.setattr(
        ui.kernel32, "GetModuleHandleW", lambda name: pytest.fail("must not ask")
    )
    monkeypatch.setattr(
        ui.user32, "LoadImageW", lambda *args: pytest.fail("nothing to load")
    )
    assert ui.load_mark(26) is None


@requires_windows
def test_frozen_launcher_uses_its_own_icon_resource(monkeypatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ui, "_mark_source", lambda: pytest.fail("resource comes first"))
    loads: list[tuple] = []
    monkeypatch.setattr(
        ui.user32, "LoadImageW",
        lambda hinst, name, kind, w, h, flags: loads.append((hinst, w, h)) or 4242,
    )
    monkeypatch.setattr(ui.kernel32, "GetModuleHandleW", lambda name: 777)

    assert ui.load_mark(26) == 4242
    # The packaged launcher's own resource is the product icon.
    assert loads == [(777, 26, 26)]


@requires_windows
def test_a_stripped_bundle_shows_no_mark_instead_of_a_wrong_one(monkeypatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ui, "_mark_source", lambda: None)
    monkeypatch.setattr(ui.user32, "LoadImageW", lambda *args: 0)
    monkeypatch.setattr(ui.kernel32, "GetModuleHandleW", lambda name: 777)
    assert ui.load_mark(26) is None


@requires_windows
def test_round_rect_gets_the_corner_diameter_not_the_radius(monkeypatch) -> None:
    """RoundRect sizes its corner ellipse; passing the radius halves the corner."""

    rounds: list[tuple] = []
    monkeypatch.setattr(ui.gdi32, "CreateSolidBrush", lambda color: 501)
    monkeypatch.setattr(ui.gdi32, "SelectObject", lambda hdc, obj: 601)
    monkeypatch.setattr(ui.gdi32, "GetStockObject", lambda index: 602)
    monkeypatch.setattr(ui.gdi32, "DeleteObject", lambda obj: 1)
    monkeypatch.setattr(
        ui.gdi32, "RoundRect", lambda *args: rounds.append(args) or 1
    )

    ui._fill_round(1, ui.Rect(0, 0, 20, 20), ui.C_ACCENT, ui.CORNER_RADIUS)
    assert rounds[-1][5:] == (ui.CORNER_RADIUS * 2, ui.CORNER_RADIUS * 2)

    pens: list[tuple] = []
    monkeypatch.setattr(
        ui.gdi32, "CreatePen",
        lambda style, width, color: pens.append((style, width, color)) or 701,
    )
    ui._stroke_round(1, ui.Rect(0, 0, 20, 20), ui.C_LINE, ui.CORNER_RADIUS, 2)
    assert pens == [(ui.PS_SOLID, 2, ui._rgb(ui.C_LINE))]
    assert rounds[-1][5:] == (ui.CORNER_RADIUS * 2, ui.CORNER_RADIUS * 2)


@requires_windows
def test_window_region_uses_the_same_diameter_as_the_paint(monkeypatch) -> None:
    regions: list[tuple] = []
    monkeypatch.setattr(
        ui.gdi32, "CreateRoundRectRgn", lambda *args: regions.append(args) or 1
    )
    monkeypatch.setattr(ui.user32, "SetWindowRgn", lambda *args: 1)
    window = object.__new__(ui.CardWindow)
    window.hwnd = 5
    window.scale = 1.5

    window._apply_region()

    width, height = ui.card_size(1.5)
    diameter = int(round(ui.CORNER_RADIUS * 1.5)) * 2
    assert regions == [(0, 0, width + 1, height + 1, diameter, diameter)]


@requires_windows
@pytest.mark.parametrize("scale", [1.0, 1.5])
def test_focus_ring_is_a_scaled_two_pixel_inset(monkeypatch, scale: float) -> None:
    """§13 asks for a 2 px inner ring; at 150 percent it must still be 2 DIP."""

    from types import SimpleNamespace

    strokes: list[tuple] = []
    monkeypatch.setattr(ui, "_fill_round", lambda *args: None)
    monkeypatch.setattr(ui, "_text", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        ui, "_stroke_round",
        lambda hdc, rect, color, radius, thickness=1: strokes.append(
            (rect, color, radius, thickness)
        ),
    )
    rect = ui.Rect(10, 10, int(round(ui.BUTTON_PRIMARY * scale)),
                   int(round(ui.BUTTON_HEIGHT * scale)))
    inset = max(1, int(round(2 * scale)))

    ui._draw_button(
        1, rect, "Open Clipper", SimpleNamespace(button=1), scale,
        primary=True, focused=True,
    )

    ring, color, radius, thickness = strokes[-1]
    assert color == ui.C_FOCUS_ON_ACCENT
    assert thickness == inset
    assert (ring.x, ring.y) == (rect.x + inset, rect.y + inset)
    assert (ring.w, ring.h) == (rect.w - 2 * inset, rect.h - 2 * inset)
    assert radius == max(1, int(round(6 * scale)) - inset)


@pytest.mark.parametrize("scale", [1.0, 1.5])
def test_a_lone_close_keeps_the_secondary_width(scale: float) -> None:
    """A lone Close is a secondary action, not the wide chosen one."""

    lone = ui.layout(
        ui.ViewState(outcome=ui.OUTCOME_UNRESOLVED, buttons=("Close",)), scale
    )
    (rect, label, ident), = lone.buttons
    assert (label, ident) == ("Close", ui.ID_PRIMARY)
    assert rect.w == int(round(ui.BUTTON_SECONDARY * scale))
    assert rect.right == lone.width - lone.pad

    two = ui.layout(
        ui.ViewState(outcome=ui.OUTCOME_UNCHANGED, buttons=("Open Clipper", "Close")),
        scale,
    )
    assert [r.w for r, _label, _ident in two.buttons] == [
        int(round(ui.BUTTON_PRIMARY * scale)),
        int(round(ui.BUTTON_SECONDARY * scale)),
    ]

