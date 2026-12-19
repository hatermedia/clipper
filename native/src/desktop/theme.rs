//! Shared typography, surfaces, interaction states and compact controls.
//! Colors correspond to the contrast roles in DESIGN.md.
use eframe::egui::{
    self, Button, Color32, Context, FontData, FontDefinitions, FontFamily, FontId, Label, Margin,
    Response, RichText, Stroke, TextEdit, TextStyle, TextureHandle, TextureOptions, Ui, Vec2, pos2,
    vec2,
};
use std::hash::Hash;

pub const APP: Color32 = Color32::from_gray(0x1a);
pub const PANEL: Color32 = Color32::from_gray(0x20);
pub const GROUP: Color32 = Color32::from_gray(0x1d);
pub const INSET: Color32 = Color32::from_gray(0x17);
pub const FIELD: Color32 = Color32::from_gray(0x29);
pub const RAISED: Color32 = Color32::from_gray(0x24);
pub const LINE: Color32 = Color32::from_gray(0x30);
pub const BORDER: Color32 = Color32::from_gray(0x48);
pub const INK: Color32 = Color32::from_gray(0x0b);
pub const TEXT: Color32 = Color32::from_gray(0xf2);
pub const SECONDARY: Color32 = Color32::from_rgb(0xc6, 0xc6, 0xcb);
pub const MUTED: Color32 = Color32::from_rgb(0x9a, 0x9a, 0xa2);
pub const BLUE: Color32 = Color32::from_rgb(0x2f, 0x9b, 0xff);
pub const HOVER: Color32 = Color32::from_rgb(0x55, 0xad, 0xff);
pub const OK: Color32 = Color32::from_rgb(0x7a, 0xc7, 0x7a);
pub const CAUTION: Color32 = Color32::from_rgb(0xd6, 0xa8, 0x4f);
pub const ERROR: Color32 = Color32::from_rgb(0xf0, 0x7a, 0x7a);
pub const SELECTED: Color32 = Color32::from_rgb(0x26, 0x39, 0x4d);
pub const SELECTED_TEXT: Color32 = Color32::from_rgb(0xdc, 0xea, 0xff);
pub const EDGE: f32 = 16.;
pub const ROW: f32 = 38.;
pub const ICON: &[u8] = include_bytes!("../../../src/clipper/assets/icon.png");
const BOLD: &str = "Inter Bold";

pub fn bold(size: f32) -> FontId {
    FontId::new(size, FontFamily::Name(BOLD.into()))
}

pub fn strong(text: impl Into<String>) -> RichText {
    RichText::new(text).font(bold(14.)).color(TEXT)
}

pub fn small(text: impl Into<String>) -> RichText {
    RichText::new(text).size(12.).color(MUTED)
}

pub fn mono(text: impl Into<String>) -> RichText {
    RichText::new(text)
        .font(FontId::monospace(13.))
        .color(SECONDARY)
}

pub fn install(ctx: &Context) -> TextureHandle {
    let mut fonts = FontDefinitions::default();
    for (name, bytes) in [
        (
            "Inter",
            include_bytes!("../../../src/clipper/assets/fonts/Inter-Regular.ttf").as_slice(),
        ),
        (
            BOLD,
            include_bytes!("../../../src/clipper/assets/fonts/Inter-Bold.ttf").as_slice(),
        ),
        (
            "Plex",
            include_bytes!("../../../src/clipper/assets/fonts/IBMPlexMono-Regular.ttf").as_slice(),
        ),
    ] {
        fonts
            .font_data
            .insert(name.into(), FontData::from_static(bytes).into());
    }
    let prop = fonts.families.entry(FontFamily::Proportional).or_default();
    prop.insert(0, "Inter".into());
    let mut headings = prop.clone();
    headings.insert(0, BOLD.into());
    fonts
        .families
        .insert(FontFamily::Name(BOLD.into()), headings);
    fonts
        .families
        .entry(FontFamily::Monospace)
        .or_default()
        .insert(0, "Plex".into());
    ctx.set_fonts(fonts);
    ctx.set_theme(egui::Theme::Dark);
    ctx.style_mut(|s| {
        s.text_styles
            .insert(TextStyle::Body, FontId::proportional(14.));
        s.text_styles
            .insert(TextStyle::Button, FontId::proportional(13.));
        s.text_styles
            .insert(TextStyle::Monospace, FontId::monospace(13.));
        s.text_styles.insert(TextStyle::Heading, bold(18.));
        s.text_styles
            .insert(TextStyle::Small, FontId::proportional(12.));
        s.animation_time = 0.08;
        s.spacing.item_spacing = vec2(8., 8.);
        s.spacing.button_padding = vec2(11., 6.);
        s.spacing.interact_size = vec2(32., 30.);
        s.spacing.combo_height = 360.;
        s.spacing.icon_width = 17.;
        s.spacing.slider_rail_height = 6.;
        // Keep a scroll cue visible above fixed action bars, even at rest.
        s.spacing.scroll.floating_width = 4.;
        s.spacing.scroll.dormant_handle_opacity = 0.55;
        s.spacing.scroll.active_handle_opacity = 0.75;
        s.spacing.scroll.handle_min_length = 28.;
        s.spacing.window_margin = Margin::same(16);
        let v = &mut s.visuals;
        v.window_fill = PANEL;
        v.panel_fill = APP;
        v.faint_bg_color = RAISED;
        v.extreme_bg_color = INSET;
        v.text_edit_bg_color = Some(FIELD);
        v.window_stroke = Stroke::new(1., BORDER);
        v.window_corner_radius = 7.into();
        v.menu_corner_radius = 5.into();
        v.hyperlink_color = HOVER;
        v.warn_fg_color = CAUTION;
        v.error_fg_color = ERROR;
        v.disabled_alpha = 0.62;
        v.selection.bg_fill = SELECTED;
        v.selection.stroke = Stroke::new(1.5, BLUE);
        for (w, fill, stroke, text) in [
            (&mut v.widgets.noninteractive, GROUP, LINE, TEXT),
            (&mut v.widgets.inactive, FIELD, BORDER, SECONDARY),
            (&mut v.widgets.hovered, LINE, MUTED, TEXT),
            (&mut v.widgets.active, SELECTED, BLUE, SELECTED_TEXT),
            (&mut v.widgets.open, SELECTED, BLUE, TEXT),
        ] {
            w.corner_radius = 5.into();
            w.expansion = 0.;
            w.bg_fill = fill;
            w.weak_bg_fill = fill;
            w.bg_stroke = Stroke::new(1., stroke);
            w.fg_stroke = Stroke::new(1.5, text);
        }
    });
    let icon = image::load_from_memory(ICON)
        .expect("compiled Clipper icon")
        .thumbnail(96, 96)
        .into_rgba8();
    let size = [icon.width() as usize, icon.height() as usize];
    ctx.load_texture(
        "Clipper",
        egui::ColorImage::from_rgba_unmultiplied(size, &icon),
        TextureOptions::LINEAR,
    )
}

pub fn primary(ui: &mut Ui, text: &str, width: f32, enabled: bool) -> Response {
    ui.scope(|ui| {
        let widgets = &mut ui.visuals_mut().widgets;
        for (style, fill) in [
            (&mut widgets.inactive, BLUE),
            (&mut widgets.hovered, HOVER),
            (&mut widgets.active, HOVER),
        ] {
            style.bg_fill = fill;
            style.weak_bg_fill = fill;
            style.bg_stroke = Stroke::NONE;
        }
        let mut button = Button::new(RichText::new(text).font(bold(13.)).color(if enabled {
            INK
        } else {
            TEXT
        }))
        .min_size(vec2(width, 36.))
        .truncate();
        if !enabled {
            button = button.fill(SELECTED);
            ui.disable();
        }
        let response = ui.add_sized([width, 36.], button);
        if response.has_focus() {
            ui.painter().rect_stroke(
                response.rect.expand(2.),
                6.,
                Stroke::new(1.5, TEXT),
                egui::StrokeKind::Outside,
            );
        }
        response
    })
    .inner
}

pub fn subtle(ui: &mut Ui, text: impl Into<String>) -> Response {
    ui.add(
        Button::new(RichText::new(text).size(13.))
            .frame_when_inactive(false)
            .truncate(),
    )
}

pub fn tab(ui: &mut Ui, name: &str, selected: bool, width: f32) -> Response {
    let text = RichText::new(name)
        .font(if selected {
            bold(13.)
        } else {
            FontId::proportional(13.)
        })
        .color(if selected { TEXT } else { SECONDARY });
    let r = ui.add(
        Button::selectable(selected, text)
            .min_size(vec2(width, 34.))
            .stroke(Stroke::NONE)
            .corner_radius(4),
    );
    if selected {
        let y = r.rect.bottom() + 4.;
        ui.painter().line_segment(
            [pos2(r.rect.left() + 8., y), pos2(r.rect.right() - 8., y)],
            Stroke::new(2., BLUE),
        );
    }
    if r.has_focus() {
        ui.painter()
            .rect_stroke(r.rect, 4., Stroke::new(1., HOVER), egui::StrokeKind::Inside);
    }
    r
}

pub fn field(ui: &mut Ui, text: &str) -> Response {
    ui.label(RichText::new(text).size(13.).color(SECONDARY))
}

pub fn section(ui: &mut Ui, text: &str) -> Response {
    ui.add_space(4.);
    ui.separator();
    ui.add_space(3.);
    ui.label(strong(text))
}

pub fn help(ui: &mut Ui, text: impl Into<String>) -> Response {
    ui.add(Label::new(small(text)).wrap())
}

pub fn single_line(
    ui: &mut Ui,
    label: &str,
    value: &mut String,
    hint: &str,
    max: usize,
) -> Response {
    let caption = field(ui, label);
    ui.add(
        TextEdit::singleline(value)
            .id_salt(label)
            .margin(Margin::symmetric(8, 7))
            .char_limit(max)
            .desired_width(f32::INFINITY)
            .hint_text(hint),
    )
    .labelled_by(caption.id)
}

pub fn choice<T: Copy + PartialEq>(
    ui: &mut Ui,
    label: &str,
    value: &mut T,
    all: &[T],
    name: impl Fn(T) -> &'static str,
) -> bool {
    let caption = field(ui, label);
    let initial = *value;
    egui::ComboBox::from_id_salt(label)
        .selected_text(name(*value))
        .width(ui.available_width())
        .truncate()
        .show_ui(ui, |ui| {
            for &item in all {
                ui.selectable_value(value, item, name(item));
            }
        })
        .response
        .labelled_by(caption.id);
    *value != initial
}

pub fn clipped(ui: &mut Ui, text: impl Into<String>, width: f32) -> Response {
    let text = text.into();
    slot_label(ui, width, 22., text.clone()).on_hover_text(text)
}

/// Reserve a column while keeping short names and long, clipped names on the
/// same left edge. `add_sized` centers the label inside the available space.
pub fn slot_label(
    ui: &mut Ui,
    width: f32,
    height: f32,
    text: impl Into<egui::WidgetText>,
) -> Response {
    let size = vec2(width.max(1.), height);
    ui.allocate_ui_with_layout(
        size,
        egui::Layout::left_to_right(egui::Align::Center),
        |ui| {
            ui.set_min_size(size);
            ui.add(Label::new(text).truncate())
        },
    )
    .inner
}

pub fn slider(ui: &mut Ui, widget: egui::Slider<'_>) -> Response {
    ui.scope(|ui| {
        let v = ui.visuals_mut();
        v.selection.bg_fill = BLUE;
        v.widgets.inactive.bg_fill = BORDER;
        v.widgets.inactive.fg_stroke = Stroke::new(2., TEXT);
        v.widgets.hovered.bg_fill = HOVER;
        v.widgets.active.bg_fill = BLUE;
        v.handle_shape = egui::style::HandleShape::Circle;
        ui.add(widget.trailing_fill(true))
    })
    .inner
}

/// Allocate a fixed slot without allowing a long filename or message to
/// enlarge adjacent columns. Its child receives its own clipping rectangle.
pub fn region<R>(
    ui: &mut Ui,
    id: impl Hash,
    rect: egui::Rect,
    layout: egui::Layout,
    content: impl FnOnce(&mut Ui) -> R,
) -> R {
    let mut area = ui.new_child(
        egui::UiBuilder::new()
            .id_salt(id)
            .max_rect(rect)
            .layout(layout),
    );
    area.set_clip_rect(rect.intersect(ui.clip_rect()));
    content(&mut area)
}

pub fn line(ui: &Ui, x: f32, y: f32, width: f32) {
    ui.painter()
        .line_segment([pos2(x, y), pos2(x + width, y)], Stroke::new(1., LINE));
}

pub fn pair(ui: &mut Ui, left: &str, right: &str) -> (bool, bool) {
    ui.horizontal(|ui| {
        let width = (ui.available_width() - ui.spacing().item_spacing.x) * 0.5;
        let button = |ui: &mut Ui, name: &str| {
            ui.add_sized(Vec2::new(width, 32.), Button::new(name).truncate())
                .clicked()
        };
        (button(ui, left), button(ui, right))
    })
    .inner
}

#[cfg(test)]
mod tests {
    use super::*;

    fn luminance(color: Color32) -> f32 {
        let lin = |v: u8| {
            let v = f32::from(v) / 255.;
            if v <= 0.04045 {
                v / 12.92
            } else {
                ((v + 0.055) / 1.055).powf(2.4)
            }
        };
        0.2126 * lin(color.r()) + 0.7152 * lin(color.g()) + 0.0722 * lin(color.b())
    }

    #[test]
    fn functional_foregrounds_meet_contrast_targets() {
        for (fg, bg) in [
            (TEXT, PANEL),
            (SECONDARY, FIELD),
            (MUTED, PANEL),
            (BLUE, APP),
            (OK, PANEL),
            (CAUTION, PANEL),
            (ERROR, GROUP),
            (SELECTED_TEXT, SELECTED),
            (BLUE, INK),
            (HOVER, INK),
        ] {
            assert!((luminance(fg) + 0.05) / (luminance(bg) + 0.05) >= 4.5);
        }
    }
}
