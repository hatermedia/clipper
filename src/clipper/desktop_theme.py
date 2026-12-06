"""Design tokens and QSS for the Clipper desktop app.

Standard library only. This module is importable without PySide6 so packaging,
tests, and tooling can read the palette and build the stylesheet without a
display. It does not touch any other Clipper module; ``desktop.py`` wires it in
with ``build_stylesheet(...)`` and keeps ownership of fonts, window chrome,
painted controls, and asset paths.

Contract for downstream code
----------------------------
``COLORS``, ``TYPE``, ``SPACE``, ``SIZE``
    Immutable attribute namespaces. Read ``COLORS.text``, ``TYPE.section``,
    ``SPACE.md``, ``SIZE.row_height``. Assignment raises ``AttributeError``.
    ``as_dict()`` and ``names()`` exist for tests and diagnostics.

``build_stylesheet(*, toggle_off, toggle_on, chevron_down, chevron_up) -> str``
    Returns the complete application QSS. The four keyword arguments are the
    existing asset locations used by the clip keep indicators, combo markers,
    and spin box arrows. They are embedded verbatim inside ``url("...")`` so the
    current PNG routing keeps working. Pass forward-slash paths, as the current
    ``desktop.py`` constants do with ``Path.as_posix()``: QSS image urls are
    plain text, not Windows paths, and backslashes are not portable there. No
    other assets are referenced and none is invented.

Object names used by this stylesheet
------------------------------------
Existing names that already exist in ``desktop.py`` and keep their styling and
meaning: ``Panel``, ``Group``, ``Footer``, ``Subhead``, ``FieldLabel``,
``EmptyState``, ``DropZone`` (with the ``dragActive`` property), ``Brand``,
``BrandSub``, ``Section``, ``Muted``, ``Status``, ``Summary``, ``PreviewPanel``,
``Preview``, ``PreviewTime``, ``Primary``, ``Accent``, ``Preset``, ``Mono``,
``HeaderButton``, ``TitleBar``, ``WindowButton``, ``WindowClose``,
``IconButton``, ``ToggleLabel``, ``ToggleState``, ``Help``, ``UpdateBar``,
``AiSetup``, ``AiSetupTitle``, ``AppDialog``, ``DialogPanel``, ``DialogTitle``,
``DialogMessage``.

Optional generic names this file also styles, for a downstream layout change
that adds them. None is required for the current tree:

* ``Workspace``: the content root under the title bar. Uses ``COLORS.app``.
* ``Inspector``: the left rail frame. Panel surface and hairline border.
* ``Results``: the right results frame. Panel surface and hairline border.
* ``Transport``: the player control row. Inset surface, no border.
* ``PressableDropZone``: alias selector next to ``DropZone`` for a future
  component rename. Both share one rule.
* ``DialogHeading``: the larger dialog title, one level above ``DialogTitle``.

Timecode and score text should be rendered with ``TYPE.mono_family``. QSS
cannot target a single tree column, so ``desktop.py`` sets that family with a
``QFont`` on the Start, End, Length, and Score columns. ``QLabel#PreviewTime``
already gets the mono family from this stylesheet.

Token map (all read-only attributes)
------------------------------------
``COLORS`` surfaces: ``app``, ``surface``, ``group``, ``inset``, ``raised``,
``field``, ``control``, ``control_hover``, ``control_pressed``,
``disabled_surface``, ``row_hover``, ``row_alternate``, ``drop_active``.
``COLORS`` lines: ``line``, ``line_strong``, ``divider``, ``control_border``,
``control_border_hover``.
``COLORS`` text: ``text``, ``secondary``, ``muted``, ``status``, ``placeholder``,
``disabled``, ``on_accent``, ``brand``, ``handle``, ``handle_hover``.
``COLORS`` accent and selection: ``accent``, ``accent_hover``,
``accent_pressed``, ``accent_soft``, ``focus``, ``selection``,
``selection_text``, ``selection_hover``.
``COLORS`` state: ``success``, ``warning``, ``caution``, ``danger``.
``COLORS`` chrome: ``groove``, ``scrollbar``, ``scrollbar_hover``,
``caption_hover``, ``caption_pressed``, ``close_hover``, ``close_pressed``,
``tooltip``, ``tooltip_border``, ``video``.

``TYPE``: ``family``, ``mono_family``, ``micro``, ``caption``, ``label``,
``body``, ``panel``, ``section``, ``wordmark``, ``dialog_body``,
``weight_regular``, ``weight_strong``, ``weight_bold``.

``SPACE``: ``hair`` (2), ``xs`` (4), ``sm`` (8), ``md`` (12), ``lg`` (16),
``xl`` (24), ``xxl`` (32), plus semantics ``edge``, ``button_gap``,
``label_gap``, ``section_gap``, ``inner_gap`` and ``expander_indent`` (48).

``SIZE``: ``border``, ``border_focus``, ``focus_offset``, ``radius_control``,
``radius_panel``, ``radius_dialog``, control paddings and
``control_min_height``/``control_min_content``, field, tight and header
paddings, ``row_height``, ``row_pad_x``/``row_pad_y``, ``table_header``,
``caption_button_width``/``caption_button_height``, ``caption_icon``,
``header_button``, ``toggle_width``/``toggle_height``, ``help``,
``indicator_width``/``indicator_height``, ``progress_height``,
``slider_groove``/``slider_handle``, ``scrollbar_vertical``/
``scrollbar_horizontal``, ``combo_dropdown``, ``spin_button``,
``chevron_width``/``chevron_height``, ``spin_chevron_width``, ``icon_glyph``,
``splitter``, ``dialog_min_width``/``dialog_max_width``.

Deliberate omissions: the painted toggle pill (``ToggleSwitch``), the caption
glyph icons, the drop shadow on dialogs, and the ``AppDialog`` accent dots are
drawn in Python and stay owned by ``desktop.py``. QSS here must not paint behind
the custom pill, so no generic ``QAbstractButton`` background is declared.

Downstream notes for the ``desktop.py`` owner
---------------------------------------------
* Call ``apply_theme`` with ``build_stylesheet(toggle_off=TOGGLE_OFF_ICON,
  toggle_on=TOGGLE_ON_ICON, chevron_down=CHEVRON_DOWN_ICON,
  chevron_up=CHEVRON_UP_ICON)``. Those four constants already exist and are
  ``Path.as_posix()`` strings. No new constant is required.
* This stylesheet already contains the indicator, combo, and spin-box rules
  that ``apply_theme`` currently appends as an f-string. When wiring, replace
  both the ``STYLESHEET`` constant and that appended block with one
  ``app.setStyleSheet(build_stylesheet(...))`` call, so the asset rules are not
  duplicated.
* Inline hex literals in ``desktop.py`` that this palette matches exactly, safe
  to replace with ``COLORS.<name>``: ``#7ac77a`` -> ``success``, ``#d6a84f`` ->
  ``caution``, ``#8f8f96`` -> ``placeholder``, ``#2f9bff`` -> ``accent``,
  ``#dceaff`` -> ``selection_text``. These are left alone here on purpose: this
  module does not edit ``desktop.py``.
* Inline colors that are close but not identical stay as they are until the
  owner decides: ``#8f8f98`` on disabled combo headers, ``#e05a5a`` and
  ``#f0b35b`` on the ``AppDialog`` accent dots, and ``#d66a6a`` on the AI state
  label. ``COLORS.danger`` is the stronger ``#f07a7a`` on purpose, because it is
  the row-error ink DESIGN.md section 4 requires.
* ``Qt.red`` on failed-file rows is 4.22:1 and under AA; use ``COLORS.danger``
  (6.24:1 on the table surface) as DESIGN.md section 4 requires.
* The Start, End, Length, and Score columns need ``TYPE.mono_family`` set with a
  ``QFont`` in ``_append_analysis``; QSS cannot address one column.
* ``SIZE`` and ``SPACE`` replace the one-off margins and paddings the layout
  owner currently hardcodes. Nothing here forces a layout change.
* Intentional differences from the old ``STYLESHEET``, all required by
  DESIGN.md: ``UpdateBar`` and ``AiSetup`` lose their 3 px left stripe and keep
  a full hairline border; buttons, fields, and the clip table carry a 2 px
  focus ring instead of a 1 px border color swap; ``QPushButton`` uses weight
  400 and reserves 600 for primary and selected states; ``Accent`` uses the
  base button padding (7/12) instead of its own 6/12, so all small accent
  buttons match each other.
"""

from __future__ import annotations

from string import Template
from typing import Any

__all__ = [
    "COLORS",
    "TYPE",
    "SPACE",
    "SIZE",
    "build_stylesheet",
]


class _Namespace:
    """Immutable named attribute namespace for design tokens."""

    def __init__(self, name: str, **values: Any) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_locked", False)
        for key, value in values.items():
            object.__setattr__(self, key, value)
        object.__setattr__(self, "_locked", True)

    def __setattr__(self, key: str, value: Any) -> None:
        raise AttributeError(f"{self._name}.{key} is frozen")

    def __delattr__(self, key: str) -> None:
        raise AttributeError(f"{self._name}.{key} is frozen")

    def __repr__(self) -> str:
        pairs = ", ".join(f"{key}={value!r}" for key, value in self.as_dict().items())
        return f"{self._name}({pairs})"

    def names(self) -> tuple[str, ...]:
        """Return the public attribute names in definition order."""

        return tuple(self.as_dict())

    def as_dict(self) -> dict[str, Any]:
        """Return a plain copy of the public attributes."""

        return {
            key: value
            for key, value in vars(self).items()
            if not key.startswith("_")
        }


# --------------------------------------------------------------------------
# color roles
# --------------------------------------------------------------------------
COLORS = _Namespace(
    "COLORS",
    # Surfaces, darkest to lightest. One dark theme, no switching.
    app="#1a1a1a",
    surface="#202020",
    group="#1d1d1d",
    inset="#171717",
    raised="#242424",
    field="#292929",
    control="#2b2b2b",
    control_hover="#333333",
    control_pressed="#262626",
    disabled_surface="#232323",
    row_hover="#252525",
    row_alternate="#202020",
    drop_active="#1d2630",
    # Hairlines. line is a panel edge, divider is an in-panel separator.
    line="#3a3a3a",
    line_strong="#3a3a3a",
    divider="#2c2c2c",
    # 3:1 against panel, field, AND control fills. #6b6b6b measured 2.73:1 on
    # the field and 2.66:1 on the button surface; this clears all three.
    control_border="#757575",
    control_border_hover="#8a8a8a",
    # Text roles.
    text="#f2f2f2",
    secondary="#c6c6cb",
    muted="#9a9aa2",
    status="#a0a0a8",
    placeholder="#8f8f96",
    disabled="#8a8a92",
    on_accent="#0b0b0b",
    brand="#ffffff",
    handle="#f4f4f6",
    handle_hover="#ffffff",
    # Accent: primary action and focus only, never decoration.
    accent="#2f9bff",
    accent_hover="#55adff",
    accent_pressed="#1f83dd",
    accent_soft="#22303c",
    focus="#57adff",
    # Selection is its own role, not accent.
    selection="#26394d",
    selection_text="#dceaff",
    selection_hover="#2d4460",
    # Semantic state ink. Text and icons only, never large fills.
    success="#7ac77a",
    warning="#d8a23f",
    caution="#d6a84f",
    danger="#f07a7a",
    # Chrome and inert parts.
    groove="#565656",
    scrollbar="#474747",
    scrollbar_hover="#5a5a5a",
    caption_hover="#2f2f2f",
    caption_pressed="#3a3a3a",
    close_hover="#c42b1c",
    close_pressed="#b02a1c",
    tooltip="#2b2b2b",
    tooltip_border="#4a4a4a",
    video="#000000",
)

# --------------------------------------------------------------------------
# type scale
# --------------------------------------------------------------------------
TYPE = _Namespace(
    "TYPE",
    family="Inter",
    mono_family="IBM Plex Mono",
    micro=10,
    caption=11,
    label=12,
    body=13,
    panel=13,
    section=14,
    wordmark=18,
    dialog_body=14,
    weight_regular=400,
    weight_strong=600,
    weight_bold=700,
)

# --------------------------------------------------------------------------
# spacing scale: 8 / 12 / 16 from Windows guidance, plus the small steps
# --------------------------------------------------------------------------
SPACE = _Namespace(
    "SPACE",
    hair=2,
    xs=4,
    sm=8,
    md=12,
    lg=16,
    xl=24,
    xxl=32,
    edge=16,
    button_gap=8,
    label_gap=12,
    section_gap=12,
    inner_gap=8,
    expander_indent=48,
)

# --------------------------------------------------------------------------
# control and layout metrics, logical pixels at 100%
# --------------------------------------------------------------------------
SIZE = _Namespace(
    "SIZE",
    border=1,
    border_focus=2,
    focus_offset=1,
    radius_control=7,
    radius_panel=8,
    radius_dialog=10,
    control_pad_x=12,
    control_pad_y=7,
    control_min_height=28,
    control_min_content=20,
    field_pad_x=9,
    field_pad_y=6,
    tight_pad_y=5,
    tight_pad_x=9,
    row_height=32,
    row_pad_y=8,
    row_pad_x=6,
    table_header=32,
    caption_button_width=46,
    caption_button_height=56,
    caption_icon=16,
    header_button=30,
    header_pad_x=10,
    header_pad_y=4,
    toggle_width=46,
    toggle_height=24,
    help=18,
    indicator_width=30,
    indicator_height=16,
    progress_height=16,
    slider_groove=4,
    slider_handle=16,
    scrollbar_vertical=10,
    scrollbar_horizontal=8,
    combo_dropdown=26,
    spin_button=20,
    chevron_width=10,
    chevron_height=6,
    spin_chevron_width=9,
    icon_glyph=18,
    splitter=4,
    dialog_min_width=440,
    dialog_max_width=500,
)

# The QSS body is a Template so brace-heavy selectors stay readable. Token
# values are interpolated by build_stylesheet; $toggle_off, $toggle_on,
# $chevron_down and $chevron_up are the only required substitutions.
_TEMPLATE = Template(
    """/* Clipper desktop theme. Generated by clipper.desktop_theme. */
QWidget {
    background: $c_app;
    color: $c_text;
    font-family: "$t_family";
    font-size: ${t_body}px;
}
QMainWindow { background: $c_app; }
QLabel { background: transparent; }

/* ---------- surfaces ---------- */
QWidget#Workspace { background: $c_app; }
QFrame#Inspector, QFrame#Results {
    background: $c_surface;
    border: ${s_border}px solid $c_line;
    border-radius: ${s_panel}px;
}
QFrame#Group {
    background: $c_group;
    border: ${s_border}px solid $c_divider;
    border-radius: ${s_panel}px;
}
QFrame#Footer {
    background: $c_group;
    border: 0;
    border-top: ${s_border}px solid $c_divider;
    border-radius: 0;
}
QGroupBox {
    background: $c_group;
    border: ${s_border}px solid $c_divider;
    border-radius: ${s_panel}px;
    margin-top: ${s_lg}px;
    padding: ${s_lg}px ${s_sm}px ${s_sm}px ${s_sm}px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: ${s_md}px;
    padding: 0 ${s_hair}px 0 ${s_hair}px;
    color: $c_text;
    font-size: ${t_panel}px;
    font-weight: $t_strong;
}
QFrame#UpdateBar, QFrame#AiSetup {
    background: $c_raised;
    border: ${s_border}px solid $c_line_strong;
    border-radius: ${s_panel}px;
}
QFrame#UpdateBar QLabel { color: $c_secondary; font-size: ${t_label}px; }
QFrame#UpdateBar QPushButton { padding: ${s_tight_y}px ${s_tight_x}px; }
QFrame#UpdateBar QPushButton:focus {
    padding: ${s_tight_y_minus}px ${s_tight_x_minus}px;
}
QLabel#AiSetupTitle { color: $c_text; font-weight: $t_strong; font-size: ${t_label}px; }

/* ---------- headings and text roles ---------- */
QLabel#Section {
    color: $c_text;
    font-size: ${t_section}px;
    font-weight: $t_strong;
}
QLabel#Subhead {
    color: $c_text;
    font-size: ${t_panel}px;
    font-weight: $t_strong;
}
QLabel#FieldLabel { color: $c_secondary; font-size: ${t_label}px; }
QLabel#Muted { color: $c_muted; font-size: ${t_caption}px; }
QLabel#Status { color: $c_status; font-size: ${t_caption}px; }
/* The progress number lives beside the meter, not inside the accent chunk.
   status ink on the footer group measures 6.49:1, so it is stable at 0/50/100. */
QLabel#ProgressValue {
    color: $c_status;
    font-size: ${t_caption}px;
    font-family: "$t_mono";
}
QLabel#Summary { color: $c_status; font-size: ${t_caption}px; }
QLabel#EmptyState { color: $c_placeholder; font-size: ${t_label}px; }
QLabel#Placeholder, QLabel#PlaceholderText { color: $c_placeholder; }
QLabel#Error, QLabel#ErrorText, QLabel#Danger { color: $c_danger; }
QLabel#Warning, QLabel#WarningText, QLabel#Caution { color: $c_warning; }
QLabel#Success, QLabel#SuccessText { color: $c_success; }
QLabel#ToggleLabel { color: $c_text; font-size: ${t_label}px; }
QLabel#ToggleState { color: $c_secondary; font-size: ${t_caption}px; min-width: 22px; }
QLabel#Brand {
    color: $c_brand;
    font-size: ${t_wordmark}px;
    font-weight: $t_bold;
}
QLabel#BrandSub { color: $c_placeholder; font-size: ${t_micro}px; }
QLabel#PreviewTime {
    color: $c_muted;
    font-family: "$t_mono";
    font-size: ${t_caption}px;
}

/* ---------- title bar ---------- */
QWidget#TitleBar {
    background: $c_app;
    border: 0;
    border-bottom: ${s_border}px solid $c_divider;
}
QPushButton#WindowButton, QPushButton#WindowClose {
    background: transparent;
    border: 0;
    border-radius: 0;
    color: $c_muted;
    padding: 0;
}
QPushButton#WindowButton:hover { background: $c_caption_hover; }
QPushButton#WindowButton:pressed { background: $c_caption_pressed; }
QPushButton#WindowClose:hover { background: $c_close_hover; }
QPushButton#WindowClose:pressed { background: $c_close_pressed; }

/* ---------- buttons ---------- */
QPushButton {
    background: $c_control;
    border: ${s_border}px solid $c_control_border;
    border-radius: ${s_control}px;
    color: $c_text;
    padding: ${s_pad_y}px ${s_pad_x}px;
    min-height: ${s_min_content}px;
}
QPushButton:hover {
    background: $c_control_hover;
    border-color: $c_control_border_hover;
}
QPushButton:pressed { background: $c_control_pressed; }
QPushButton:focus {
    border: ${s_focus}px solid $c_focus;
    padding: ${s_pad_y_focus}px ${s_pad_x_focus}px;
}
QPushButton:disabled {
    background: $c_disabled_surface;
    border-color: $c_line;
    color: $c_disabled;
}
QPushButton#Primary, QPushButton#Accent {
    background: $c_accent;
    border: ${s_border}px solid $c_accent;
    color: $c_on_accent;
    font-weight: $t_strong;
}
QPushButton#Primary { padding: ${s_pad_y_primary}px ${s_pad_x_primary}px; }
QPushButton#Primary:hover, QPushButton#Accent:hover {
    background: $c_accent_hover;
    border-color: $c_accent_hover;
}
QPushButton#Primary:pressed, QPushButton#Accent:pressed {
    background: $c_accent_pressed;
    border-color: $c_accent_pressed;
}
QPushButton#Primary:focus, QPushButton#Accent:focus {
    border: ${s_focus}px solid $c_on_accent;
    padding: ${s_pad_y_primary_focus}px ${s_pad_x_primary_focus}px;
}
QPushButton#Primary:disabled, QPushButton#Accent:disabled {
    background: $c_accent_soft;
    border-color: $c_line;
    color: $c_disabled;
}
QPushButton#Preset {
    background: $c_control;
    border: ${s_border}px solid $c_control_border;
    color: $c_secondary;
}
QPushButton#Preset:hover { background: $c_control_hover; }
QPushButton#Preset:checked {
    background: $c_selection;
    border-color: $c_line_strong;
    color: $c_selection_text;
    font-weight: $t_strong;
}
QPushButton#Preset:checked:hover { background: $c_selection_hover; }
QPushButton#Preset:disabled {
    background: $c_disabled_surface;
    border-color: $c_line;
    color: $c_disabled;
}
QPushButton#Mono { font-size: ${t_caption}px; padding: ${s_tight_y}px ${s_tight_x}px; }
QPushButton#Mono:focus {
    padding: ${s_tight_y_minus}px ${s_tight_x_minus}px;
}
QPushButton#Mono:checked {
    background: $c_selection;
    border-color: $c_line_strong;
    color: $c_selection_text;
}
QPushButton#HeaderButton {
    background: transparent;
    border: ${s_border}px solid transparent;
    border-radius: $px_radius_control;
    color: $c_secondary;
    font-size: ${t_caption}px;
    padding: ${s_header_y}px ${s_header_x}px;
    min-height: ${s_min_content}px;
}
QPushButton#HeaderButton:hover {
    background: $c_control_hover;
    border-color: $c_control_border;
    color: $c_text;
}
QPushButton#HeaderButton:pressed { background: $c_control_pressed; }
QPushButton#HeaderButton:focus {
    border: ${s_focus}px solid $c_focus;
    padding: ${s_header_y_minus}px ${s_header_x_minus}px;
}
QPushButton#IconButton {
    background: transparent;
    border: 0;
    color: $c_muted;
    font-size: ${s_icon}px;
    padding: 0;
}
QPushButton#IconButton:hover { background: $c_control_hover; color: $c_text; }
QPushButton#IconButton:focus { border: ${s_focus}px solid $c_focus; }
QLabel#Help {
    background: $c_control;
    border: ${s_border}px solid $c_control_border;
    border-radius: 9px;
    color: $c_muted;
    font-size: ${t_micro}px;
    min-width: ${s_help}px;
    max-width: ${s_help}px;
    min-height: ${s_help}px;
    max-height: ${s_help}px;
}
QLabel#Help:hover {
    color: $c_text;
    border-color: $c_accent;
    background: $c_control_hover;
}

/* ---------- drop zone ---------- */
QFrame#DropZone, QFrame#PressableDropZone {
    background: $c_group;
    /* control_border, not scrollbar: the dashed edge is a control boundary and
       must clear 3:1 against the group surface. */
    border: ${s_border}px dashed $c_control_border;
    border-radius: ${s_panel}px;
}
QFrame#DropZone:hover, QFrame#PressableDropZone:hover {
    border: ${s_border}px solid $c_accent;
    background: $c_drop_active;
}
QFrame#DropZone:focus, QFrame#PressableDropZone:focus {
    border: ${s_border}px solid $c_focus;
    background: $c_drop_active;
}
QFrame#DropZone[dragActive="true"], QFrame#PressableDropZone[dragActive="true"] {
    border: ${s_border}px solid $c_accent;
    background: $c_drop_active;
}

/* ---------- fields ---------- */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: $c_field;
    border: ${s_border}px solid $c_control_border;
    border-radius: ${s_control}px;
    color: $c_text;
    padding: ${s_field_y}px ${s_field_x}px;
    min-height: ${s_min_content}px;
    selection-background-color: $c_accent;
    selection-color: $c_on_accent;
}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    border-color: $c_control_border_hover;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: ${s_focus}px solid $c_focus;
    padding: ${s_field_y_focus}px ${s_field_x_focus}px;
}
QComboBox:focus { padding-right: 27px; }
QSpinBox:focus { padding-right: 21px; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    background: $c_disabled_surface;
    border-color: $c_line;
    color: $c_disabled;
}
QLineEdit[readOnly="true"] { color: $c_secondary; }
QComboBox { padding-right: 28px; }
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: ${s_combo_dd}px;
    border: 0;
    background: transparent;
}
QComboBox::down-arrow {
    image: url("$chevron_down");
    width: ${s_chevron_w}px;
    height: ${s_chevron_h}px;
}
QComboBox::down-arrow:on { image: url("$chevron_up"); }
QComboBox QAbstractItemView {
    background: $c_field;
    border: ${s_border}px solid $c_tooltip_border;
    border-radius: $px_radius_control;
    color: $c_text;
    outline: 0;
    padding: ${s_hair}px;
    selection-background-color: $c_selection;
    selection-color: $c_selection_text;
}
QComboBox QAbstractItemView::item {
    min-height: ${s_combo_item}px;
    padding: ${s_hair}px ${s_sm}px;
}
QComboBox QAbstractItemView::item:disabled {
    color: $c_disabled;
    font-weight: $t_strong;
}
QSpinBox { padding-right: 22px; }
QSpinBox::up-button, QSpinBox::down-button {
    width: ${s_spin}px;
    background: $c_raised;
    border: 0;
}
QSpinBox::up-button {
    subcontrol-position: top right;
    border-top-right-radius: $px_radius_control;
}
QSpinBox::down-button {
    subcontrol-position: bottom right;
    border-bottom-right-radius: $px_radius_control;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {
    background: $c_control_hover;
}
QSpinBox::up-arrow {
    image: url("$chevron_up");
    width: ${s_spin_chevron_w}px;
    height: ${s_chevron_h}px;
}
QSpinBox::down-arrow {
    image: url("$chevron_down");
    width: ${s_spin_chevron_w}px;
    height: ${s_chevron_h}px;
}

/* ---------- tables ---------- */
QTreeWidget, QTreeView, QTableView {
    background: $c_group;
    border: ${s_focus}px solid $c_line_strong;
    border-radius: 0;
    alternate-background-color: $c_row_alternate;
    color: $c_text;
}
QTreeWidget::item, QTreeView::item, QTableView::item {
    padding: ${s_row_y}px ${s_row_x}px;
    border: 0;
}
/* Keyboard focus must be visible on the current row even when it is not the
   selected row (spreadsheet multi-select, cleared selection). Selection keeps
   row.selected; this is the separate focus role DESIGN.md section 7 requires. */
QTreeWidget::item:focus, QTreeView::item:focus, QTableView::item:focus {
    border: ${s_border}px dotted $c_focus;
}
QTreeWidget::item:hover, QTreeView::item:hover, QTableView::item:hover {
    background: $c_row_hover;
}
QTreeWidget::item:selected, QTreeView::item:selected, QTableView::item:selected {
    background: $c_selection;
    color: $c_selection_text;
}
QTreeWidget:focus, QTreeView:focus, QTableView:focus {
    border-color: $c_focus;
}
QTreeWidget::indicator, QTreeView::indicator {
    width: ${s_ind_w}px;
    height: ${s_ind_h}px;
    border: 0;
    background: transparent;
    image: url("$toggle_off");
}
QTreeWidget::indicator:checked, QTreeView::indicator:checked {
    image: url("$toggle_on");
}
QHeaderView::section {
    background: $c_raised;
    color: $c_muted;
    border: 0;
    border-bottom: ${s_border}px solid $c_line_strong;
    padding: ${s_sm}px;
    font-size: ${t_micro}px;
    font-weight: $t_strong;
}
QTableCornerButton::section {
    background: $c_raised;
    border: 0;
    border-bottom: ${s_border}px solid $c_line_strong;
}
QListWidget {
    background: $c_surface;
    border: ${s_border}px solid $c_line;
    border-radius: $px_radius_control;
    color: $c_secondary;
    outline: 0;
}
QListWidget:focus { border-color: $c_focus; }
QListWidget::item { padding: ${s_sm}px; border: 0; }
QListWidget::item:hover { background: $c_row_hover; }
QListWidget::item:selected { background: $c_selection; color: $c_selection_text; }

/* ---------- tabs, preview, evidence ---------- */
QTabWidget::pane {
    background: $c_inset;
    border: ${s_border}px solid $c_line;
    border-radius: ${s_panel}px;
}
QTabBar::tab {
    background: $c_raised;
    border: ${s_border}px solid $c_line;
    border-bottom: 0;
    border-top-left-radius: $px_radius_control;
    border-top-right-radius: $px_radius_control;
    color: $c_muted;
    padding: ${s_sm}px ${s_md}px;
    margin-right: ${s_hair}px;
}
QTabBar::tab:selected { background: $c_inset; color: $c_text; }
QTabBar::tab:hover { color: $c_text; }
/* Widget-level focus: Qt documents :hover/:pressed on subcontrols, not :focus. */
QTabBar:focus { border: ${s_border}px solid $c_focus; border-radius: $px_radius_control; }
QFrame#PreviewPanel {
    background: $c_inset;
    border: ${s_border}px solid $c_line;
    border-radius: $px_radius_control;
}
QLabel#Preview {
    background: $c_inset;
    border: 0;
    border-radius: $px_radius_control;
    color: $c_placeholder;
    padding: ${s_lg}px;
}
QVideoWidget { background: $c_video; }
QTextBrowser {
    background: $c_inset;
    border: 0;
    color: $c_secondary;
    padding: ${s_sm}px;
    selection-background-color: $c_accent;
    selection-color: $c_on_accent;
}
QScrollArea { background: transparent; border: 0; }

/* ---------- sliders and progress ---------- */
QSlider::groove:horizontal {
    height: ${s_groove}px;
    background: $c_groove;
    border-radius: ${s_hair}px;
}
QSlider::sub-page:horizontal { background: $c_accent; border-radius: ${s_hair}px; }
QSlider::handle:horizontal {
    width: ${s_handle}px;
    margin: -6px 0;
    border-radius: 8px;
    background: $c_handle;
}
QSlider::handle:horizontal:hover { background: $c_handle_hover; }
/* Verified in the shipped window: a subcontrol :focus rule paints the handler
   ring correctly. The widget-level ``QSlider:focus::handle`` form is mis-parsed
   by Qt and leaks a border around the whole slider, so it is not used. */
QSlider::handle:horizontal:focus {
    background: $c_handle_hover;
    border: ${s_focus}px solid $c_focus;
}
QSlider::sub-page:horizontal:disabled { background: $c_scrollbar; }
QSlider::handle:horizontal:disabled { background: $c_disabled; }
/* The frame height is set in code with SIZE.progress_height; a QSS ``height``
   on the widget rule is inert and was removed on purpose. */
QProgressBar {
    background: $c_field;
    border: ${s_border}px solid $c_line;
    border-radius: 5px;
    color: $c_status;
    font-size: ${t_micro}px;
    min-height: ${s_progress}px;
    max-height: ${s_progress}px;
    text-align: center;
}
QProgressBar::chunk { background: $c_accent; border-radius: 4px; }

/* ---------- scrollbars and splitter ---------- */
QScrollBar:vertical { background: transparent; width: ${s_sb_v}px; margin: 2px; }
QScrollBar::handle:vertical {
    background: $c_scrollbar;
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover { background: $c_scrollbar_hover; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: ${s_sb_h}px; margin: 2px; }
QScrollBar::handle:horizontal {
    background: $c_line_strong;
    border-radius: 4px;
    min-width: 24px;
}
QScrollBar::handle:horizontal:hover { background: $c_scrollbar; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QSplitter::handle { background: $c_app; }
QSplitter::handle:horizontal { width: ${s_splitter}px; }
QSplitter::handle:vertical { height: ${s_splitter}px; }
QSplitter::handle:hover { background: $c_caption_hover; }

/* ---------- tooltip ---------- */
QToolTip {
    background: $c_tooltip;
    border: ${s_border}px solid $c_tooltip_border;
    color: $c_text;
    font-size: ${t_caption}px;
    padding: ${s_hair}px ${s_row_x}px;
}

/* ---------- dialogs ---------- */
QDialog { background: $c_app; }
QDialog#AppDialog { background: transparent; }
QFrame#DialogPanel {
    background: $c_raised;
    border: ${s_border}px solid $c_line_strong;
    border-radius: ${s_dialog}px;
}
QLabel#DialogHeading {
    color: $c_text;
    font-size: ${t_body}px;
    font-weight: $t_strong;
}
"""
)


def build_stylesheet(
    *,
    toggle_off: str,
    toggle_on: str,
    chevron_down: str,
    chevron_up: str,
) -> str:
    """Return the application stylesheet with the existing clip assets wired in.

    ``toggle_off`` and ``toggle_on`` are the keep-indicator PNG paths, and
    ``chevron_down``/``chevron_up`` are the combo and spin-box marker PNGs. All
    four are the same files ``desktop.py`` already uses, passed in so this
    module never guesses at asset locations or invents new ones. Use the same
    forward-slash form as ``TOGGLE_ON_ICON`` and friends (``Path.as_posix()``).
    """

    values = {
        "s_border": SIZE.border,
        "s_focus": SIZE.border_focus,
        "s_panel": SIZE.radius_panel,
        "s_dialog": SIZE.radius_dialog,
        "s_control": SIZE.radius_control,
        "s_pad_x": SIZE.control_pad_x,
        "s_pad_y": SIZE.control_pad_y,
        "s_pad_x_focus": SIZE.control_pad_x - 1,
        "s_pad_y_focus": SIZE.control_pad_y - 1,
        "s_pad_x_primary": SIZE.control_pad_x + 2,
        "s_pad_y_primary": SIZE.control_pad_y + 1,
        "s_pad_x_primary_focus": SIZE.control_pad_x + 1,
        "s_pad_y_primary_focus": SIZE.control_pad_y,
        "s_min_content": SIZE.control_min_content,
        "s_tight_x": SIZE.tight_pad_x,
        "s_tight_y": SIZE.tight_pad_y,
        "s_tight_x_minus": SIZE.tight_pad_x - 1,
        "s_tight_y_minus": SIZE.tight_pad_y - 1,
        "s_header_x": SIZE.header_pad_x,
        "s_header_y": SIZE.header_pad_y,
        "s_header_x_minus": SIZE.header_pad_x - 1,
        "s_header_y_minus": SIZE.header_pad_y - 1,
        "s_field_x": SIZE.field_pad_x,
        "s_field_y": SIZE.field_pad_y,
        "s_field_x_focus": SIZE.field_pad_x - 1,
        "s_field_y_focus": SIZE.field_pad_y - 1,
        "s_row_y": SIZE.row_pad_y,
        "s_row_x": SIZE.row_pad_x,
        "s_ind_w": SIZE.indicator_width,
        "s_ind_h": SIZE.indicator_height,
        "s_combo_dd": SIZE.combo_dropdown,
        "s_combo_item": 24,
        "s_spin": SIZE.spin_button,
        "s_icon": SIZE.icon_glyph,
        "s_splitter": SIZE.splitter,
        "s_chevron_w": SIZE.chevron_width,
        "s_chevron_h": SIZE.chevron_height,
        "s_spin_chevron_w": SIZE.spin_chevron_width,
        "s_help": SIZE.help,
        "s_groove": SIZE.slider_groove,
        "s_handle": SIZE.slider_handle,
        "s_progress": SIZE.progress_height,
        "s_sb_v": SIZE.scrollbar_vertical,
        "s_sb_h": SIZE.scrollbar_horizontal,
        "s_hair": SPACE.hair,
        "s_sm": SPACE.sm,
        "s_md": SPACE.md,
        "s_lg": SPACE.lg,
        "c_app": COLORS.app,
        "c_surface": COLORS.surface,
        "c_group": COLORS.group,
        "c_inset": COLORS.inset,
        "c_raised": COLORS.raised,
        "c_field": COLORS.field,
        "c_control": COLORS.control,
        "c_control_hover": COLORS.control_hover,
        "c_control_pressed": COLORS.control_pressed,
        "c_disabled_surface": COLORS.disabled_surface,
        "c_drop_active": COLORS.drop_active,
        "c_line": COLORS.line,
        "c_line_strong": COLORS.line_strong,
        "c_divider": COLORS.divider,
        "c_control_border": COLORS.control_border,
        "c_control_border_hover": COLORS.control_border_hover,
        "c_text": COLORS.text,
        "c_brand": COLORS.brand,
        "c_handle": COLORS.handle,
        "c_handle_hover": COLORS.handle_hover,
        "c_secondary": COLORS.secondary,
        "c_muted": COLORS.muted,
        "c_status": COLORS.status,
        "c_placeholder": COLORS.placeholder,
        "c_disabled": COLORS.disabled,
        "c_on_accent": COLORS.on_accent,
        "c_accent": COLORS.accent,
        "c_accent_hover": COLORS.accent_hover,
        "c_accent_pressed": COLORS.accent_pressed,
        "c_accent_soft": COLORS.accent_soft,
        "c_focus": COLORS.focus,
        "c_selection": COLORS.selection,
        "c_selection_text": COLORS.selection_text,
        "c_selection_hover": COLORS.selection_hover,
        "px_radius_control": f"{SIZE.radius_control}px",
        "c_success": COLORS.success,
        "c_warning": COLORS.warning,
        "c_danger": COLORS.danger,
        "c_row_hover": COLORS.row_hover,
        "c_row_alternate": COLORS.row_alternate,
        "c_scrollbar": COLORS.scrollbar,
        "c_groove": COLORS.groove,
        "c_scrollbar_hover": COLORS.scrollbar_hover,
        "c_caption_hover": COLORS.caption_hover,
        "c_caption_pressed": COLORS.caption_pressed,
        "c_close_hover": COLORS.close_hover,
        "c_close_pressed": COLORS.close_pressed,
        "c_tooltip_border": COLORS.tooltip_border,
        "c_tooltip": COLORS.tooltip,
        "c_video": COLORS.video,
        "t_family": TYPE.family,
        "t_mono": TYPE.mono_family,
        "t_micro": TYPE.micro,
        "t_caption": TYPE.caption,
        "t_label": TYPE.label,
        "t_body": TYPE.body,
        "t_panel": TYPE.panel,
        "t_section": TYPE.section,
        "t_wordmark": TYPE.wordmark,
        "t_dialog_body": TYPE.dialog_body,
        "t_strong": TYPE.weight_strong,
        "t_bold": TYPE.weight_bold,
        "toggle_off": toggle_off,
        "toggle_on": toggle_on,
        "chevron_down": chevron_down,
        "chevron_up": chevron_up,
    }
    return _TEMPLATE.substitute(values)
