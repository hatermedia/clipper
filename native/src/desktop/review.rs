use super::{Dialog, Inspector, Page, Workbench, clip_title, count, human_path, theme::*};
use clipper_core::{
    assets::Package,
    export,
    model::{Clip, Framing, clock, label},
};
use eframe::egui::{
    self, Align, Align2, Button, Color32, CursorIcon, FontId, Frame, Label, Layout, Margin, Pos2,
    Rect, RichText, ScrollArea, Sense, Slider, Stroke, StrokeKind, TextEdit, Ui, WidgetInfo,
    WidgetType, pos2, vec2,
};

const TITLE: f32 = 44.;
const TRANSPORT: f32 = 48.;
const SPLIT: f32 = 8.;
const TABLE_TITLE: f32 = 50.;
const COLUMNS: f32 = 28.;

fn viewer_height(height: f32, share: f32) -> f32 {
    let free = (height - TITLE - TRANSPORT - SPLIT).max(1.);
    let content = free - TABLE_TITLE - COLUMNS;
    let max = (content - 2. * ROW).max(1.);
    let target = if (share - 0.59).abs() < 0.001 {
        // Fit whole rows on launch. After the user drags the splitter, the
        // viewer should follow the pointer without snapping.
        let initial = (free * share).min((content - 4. * ROW).max(240.));
        let rows = ((content - initial) / ROW).round();
        content - rows * ROW
    } else {
        free * share
    };
    target.clamp(185_f32.min(max), max)
}

fn row_offset(index: usize, count: usize, height: f32) -> f32 {
    let rows = ((height / ROW).floor() as usize).max(1);
    let first = index
        .saturating_sub(rows / 2)
        .min(count.saturating_sub(rows));
    first as f32 * ROW
}

pub(super) fn timecode(t: f64) -> String {
    let tenth = (t * 10.).round() as u64;
    format!("{}.{}", clock((tenth / 10) as f64), tenth % 10)
}

fn horizontal() -> Layout {
    Layout::left_to_right(Align::Center)
}

fn band(rect: Rect, top: f32, height: f32, margin: f32) -> Rect {
    Rect::from_min_max(
        pos2(rect.left() + margin, top),
        pos2(rect.right() - margin, top + height),
    )
}

impl Workbench {
    pub(super) fn review(&mut self, ui: &mut Ui) {
        if self.paths.is_empty() && self.scan.is_none() {
            self.welcome(ui);
            return;
        }
        let bounds = ui.max_rect();
        let height = if self.expanded {
            (bounds.height() - TITLE - TRANSPORT).max(1.)
        } else {
            viewer_height(bounds.height(), self.prefs.viewer_fraction)
        };
        let top = bounds.top();
        let title = band(bounds, top, TITLE, EDGE);
        let viewer = band(bounds, title.bottom(), height, 0.);
        let controls = band(bounds, viewer.bottom(), TRANSPORT, 12.);
        region(ui, "source-title", title, horizontal(), |ui| {
            self.video_title(ui)
        });
        self.picture(ui, viewer);
        region(ui, "transport", controls, horizontal(), |ui| {
            self.transport(ui)
        });
        if self.expanded {
            return;
        }
        let split = band(bounds, controls.bottom(), SPLIT, 0.);
        let handle = ui
            .interact(split, ui.id().with("viewer-split"), Sense::click_and_drag())
            .on_hover_cursor(CursorIcon::ResizeVertical)
            .on_hover_text("Drag to resize the viewer. Double-click to reset.");
        let fg = if handle.hovered() || handle.dragged() {
            BLUE
        } else {
            BORDER
        };
        ui.painter().rect_filled(split, 0., APP);
        ui.painter().rect_filled(
            Rect::from_center_size(split.center(), vec2(44., 3.)),
            1.,
            fg,
        );
        if handle.dragged() {
            let free = (bounds.height() - TITLE - TRANSPORT - SPLIT).max(1.);
            self.prefs.viewer_fraction =
                ((height + handle.drag_delta().y) / free).clamp(0.32, 0.80);
        }
        if handle.double_clicked() {
            self.prefs.viewer_fraction = 0.59;
        }
        let list = Rect::from_min_max(split.left_bottom(), bounds.max);
        region(ui, "clip-list", list, Layout::top_down(Align::Min), |ui| {
            self.table(ui)
        });
    }

    fn welcome(&mut self, ui: &mut Ui) {
        let rect = ui.max_rect();
        let w = (rect.width() - 72.).clamp(320., 678.);
        let recent = !self.catalog.scans.is_empty();
        let missing = self.tools.is_none();
        let h = if recent { 426. } else { 274. };
        let top = rect.top() + ((rect.height() - h) * 0.42).max(24.);
        let zone = Rect::from_min_size(pos2(rect.center().x - w * 0.5, top), vec2(w, 252.));
        ui.painter().rect_filled(zone, 9., INSET);
        ui.painter()
            .rect_stroke(zone, 9., Stroke::new(1., BORDER), StrokeKind::Inside);
        let inside = zone.shrink2(vec2(24., 24.));
        region(ui, "open", inside, Layout::top_down(Align::Center), |ui| {
            let (icon, _) = ui.allocate_exact_size(vec2(52., 44.), Sense::hover());
            film_mark(ui, icon);
            ui.add_space(5.);
            ui.label(
                RichText::new(if missing {
                    "Set up video tools"
                } else {
                    "Open a recording"
                })
                .font(bold(21.)),
            );
            if missing {
                ui.label(
                    RichText::new("Preview, detection and export need FFmpeg and ffprobe.")
                        .color(SECONDARY),
                );
                ui.add_space(6.);
                if primary(ui, "Set up FFmpeg", 164., !self.busy()).clicked() {
                    self.dialog = Some(Dialog::Setup(vec![Package::Ffmpeg]));
                }
                help(
                    ui,
                    "You can also point CLIPPER_FFMPEG_DIR at an installed copy.",
                );
                return;
            }
            ui.label(
                RichText::new("Drop videos or a folder anywhere in this window.").color(SECONDARY),
            );
            ui.add_space(7.);
            let (buttons, _) = ui.allocate_exact_size(vec2(267., 38.), Sense::hover());
            region(ui, "choose", buttons, horizontal(), |ui| {
                if primary(ui, "Open files", 128., !self.busy())
                    .on_hover_text("Ctrl+O")
                    .clicked()
                {
                    self.pick(false, false);
                }
                if ui
                    .add_enabled(
                        !self.busy(),
                        Button::new("Open folder").min_size(vec2(128., 36.)),
                    )
                    .on_hover_text("Ctrl+Shift+O")
                    .clicked()
                {
                    self.pick(true, false);
                }
            });
            help(ui, "MP4, MKV, MOV, WebM and other video formats");
        });
        if recent {
            let rect = Rect::from_min_max(
                zone.left_bottom() + vec2(0., 24.),
                pos2(zone.right(), rect.bottom() - EDGE),
            );
            region(ui, "recent", rect, Layout::top_down(Align::Min), |ui| {
                ui.horizontal(|ui| {
                    ui.label(strong("Recent scans"));
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if subtle(ui, "View library").clicked() {
                            self.navigate(Page::Library);
                        }
                    });
                });
                let mut open = None;
                for item in self.catalog.scans.iter().take(3) {
                    let name = format!("{}     ·     {}", item.title, count(item.count, "clip"));
                    if ui
                        .add_enabled(
                            !self.busy(),
                            Button::new(name).truncate().min_size(vec2(w, 32.)),
                        )
                        .clicked()
                    {
                        open = Some(item.id.clone());
                    }
                }
                if let Some(id) = open {
                    self.open_scan(&id);
                }
            });
        }
    }

    fn video_title(&mut self, ui: &mut Ui) {
        let text = self.video().map_or_else(
            || {
                self.paths
                    .first()
                    .map_or_else(|| "Recordings".into(), |p| label(p))
            },
            |clip| label(&clip.source),
        );
        let path = self
            .video()
            .map_or_else(|| text.clone(), |clip| human_path(&clip.source));
        let meta = self.video().map(|clip| {
            let (w, h) = clip.media.oriented_size();
            format!("{w} × {h}  ·  {}", clock(clip.media.duration))
        });
        let resizable = self.inspector == Inspector::Export
            && self.prefs.export.format.dimensions().is_some()
            && self.current().is_some();
        let can_trim =
            !resizable && self.current().is_some() && self.draft.is_none() && !self.expanded;
        let wide = ui.available_width() > 675.;
        let name_width = ui.available_width()
            - if wide { 372. } else { 202. }
            - if resizable {
                64.
            } else if can_trim {
                92.
            } else {
                0.
            };
        slot_label(ui, name_width.max(40.), 26., strong(text)).on_hover_text(path);
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            let expand = if self.expanded { "Restore" } else { "Expand" };
            if ui
                .add_enabled(
                    self.video().is_some(),
                    Button::new(expand).frame_when_inactive(false),
                )
                .on_hover_text("Toggle a larger preview (F)")
                .clicked()
            {
                self.expanded = !self.expanded;
            }
            if resizable {
                ui.checkbox(&mut self.preview_framing, "Preview framing")
                    .on_hover_text("Compare the selected crop with the recording. The final export rounds to even pixels.");
            } else if self.draft.is_none() && !self.expanded {
                if ui
                    .add_enabled(
                        !self.reviewing_locked()
                            && (!self.files.is_empty() || self.current().is_some()),
                        Button::new("New cut"),
                    )
                    .on_hover_text("Pick a range from the full recording")
                    .clicked()
                {
                    self.begin_manual(false);
                }
                if can_trim && ui
                    .add_enabled(!self.reviewing_locked(), Button::new("Trim clip"))
                    .on_hover_text("Edit this clip's start and end (T)")
                    .clicked()
                {
                    self.begin_trim();
                }
            } else if let Some(draft) = &self.draft {
                ui.label(small(if draft.preview.is_some() { "Cut preview" } else { "Full recording" }));
            }
            if wide && let Some(meta) = meta {
                ui.label(small(meta))
                    .on_hover_text("Frame size after rotation and recording length. Pixel shape can change the displayed proportions.");
            }
        });
    }

    fn picture(&mut self, ui: &mut Ui, rect: Rect) {
        ui.painter().rect_filled(rect, 0., INK);
        let can_relink = !self.player.error.is_empty()
            && self.current().is_some()
            && self.draft.is_none()
            && self.tools.is_some();
        let status = if !self.player.error.is_empty() {
            Some((
                "Preview unavailable",
                ERROR,
                super::display_paths(&self.player.error),
            ))
        } else if self.tools.is_none() {
            Some((
                "FFmpeg is missing",
                CAUTION,
                "Open Hardware to set up video tools.".into(),
            ))
        } else if self.video().is_none() {
            if self.scan.as_ref().is_some_and(|s| !s.clips.is_empty()) {
                Some((
                    "No matching clips",
                    MUTED,
                    "Change the search or clear the filters.".into(),
                ))
            } else {
                Some((
                    "No preview selected",
                    MUTED,
                    "Open a recording or choose a new cut.".into(),
                ))
            }
        } else if self.player.loading() && self.player.texture.is_none() {
            Some(("Loading frame...", SECONDARY, String::new()))
        } else {
            self.player.before_picture.map(|first| {
                (
                    "Before the first picture",
                    SECONDARY,
                    format!("Video starts at {} in this recording.", timecode(first)),
                )
            })
        };
        if let Some((title, color, detail)) = status {
            let inset = rect.shrink2(vec2(30., 12.));
            region(
                ui,
                "picture-status",
                inset,
                Layout::top_down(Align::Center),
                |ui| {
                    ui.add_space((inset.height() * 0.5 - 42.).max(5.));
                    ui.label(strong(title).color(color));
                    if !detail.is_empty() {
                        ui.add(Label::new(small(&detail)).truncate())
                            .on_hover_text(detail);
                    }
                    if can_relink && ui.add_enabled(!self.busy(), Button::new("Locate original..."))
                        .on_hover_text("Choose the original recording and save the updated review as a copy.")
                        .clicked() {
                        self.locate_original();
                    }
                },
            );
            return;
        }
        if let Some(texture) = &self.player.texture {
            let image_size = texture.size_vec2();
            let full = Rect::from_min_max(Pos2::ZERO, pos2(1., 1.));
            if self.inspector == Inspector::Export
                && self.preview_framing
                && let Some(clip) = self.current()
                && let Some((w, h)) = self.prefs.export.format.dimensions()
            {
                let aspect = image_size.x / image_size.y;
                let [x0, y0, x1, y1] =
                    export::preview_crop(clip, &self.prefs.export, aspect, self.player.position);
                let uv = Rect::from_min_max(pos2(x0, y0), pos2(x1, y1));
                let output_aspect = w as f32 / h as f32;
                let (source, output) = comparison_rects(rect, aspect, output_aspect, self.expanded);
                let painter = ui.painter();
                if let Some(source) = source {
                    let visible = Rect::from_min_max(
                        source.min + vec2(source.width() * x0, source.height() * y0),
                        source.min + vec2(source.width() * x1, source.height() * y1),
                    );
                    painter.image(texture.id(), source, full, Color32::from_gray(105));
                    painter.image(texture.id(), visible, uv, Color32::WHITE);
                    painter.rect_stroke(visible, 0., Stroke::new(1.5, HOVER), StrokeKind::Inside);
                    for (frame, text) in [(source, "Original"), (output, "Export")] {
                        painter.text(
                            pos2(frame.center().x, frame.top() - 14.),
                            Align2::CENTER_CENTER,
                            text,
                            FontId::proportional(12.),
                            SECONDARY,
                        );
                    }
                }
                painter.rect_filled(output, 0., Color32::BLACK);
                let target = if self.prefs.export.framing == Framing::Fit {
                    fitted(output, aspect)
                } else {
                    output
                };
                painter.image(texture.id(), target, uv, Color32::WHITE);
                painter.rect_stroke(output, 0., Stroke::new(1., BORDER), StrokeKind::Inside);
            } else {
                ui.painter().image(
                    texture.id(),
                    fitted(rect, image_size.x / image_size.y),
                    full,
                    Color32::WHITE,
                );
            }
            let response = ui
                .interact(rect, ui.id().with("preview-picture"), Sense::click())
                .on_hover_cursor(CursorIcon::PointingHand);
            response.widget_info(|| {
                WidgetInfo::labeled(
                    WidgetType::Button,
                    true,
                    if self.player.playing() {
                        "Pause recording"
                    } else {
                        "Play recording"
                    },
                )
            });
            if response.clicked() {
                self.play_pause();
            }
        }
    }

    fn transport(&mut self, ui: &mut Ui) {
        let Some((start, end)) = self.video().map(|c| (c.start, c.end)) else {
            return;
        };
        if self.tools.is_none() {
            if ui
                .add_enabled(!self.busy(), Button::new("Set up FFmpeg"))
                .clicked()
            {
                self.dialog = Some(Dialog::Setup(vec![Package::Ffmpeg]));
            }
            return;
        }
        let playing = self.player.playing();
        let compact = ui.available_width() < 735.;
        let playing_label = if playing { "Pause" } else { "Play" };
        ui.spacing_mut().item_spacing.x = 6.;
        if ui
            .add_sized([64., 30.], Button::new(playing_label))
            .on_hover_text("Space")
            .clicked()
        {
            self.play_pause();
        }
        if subtle(ui, "-5s")
            .on_hover_text("Back five seconds (Left)")
            .clicked()
        {
            self.seek(self.player.position - 5., playing);
        }
        if subtle(ui, "+5s")
            .on_hover_text("Forward five seconds (Right)")
            .clicked()
        {
            self.seek(self.player.position + 5., playing);
        }
        let mut cursor = self
            .scrubbing
            .map_or(self.player.position, |(t, _)| t)
            .clamp(start, end);
        let extra = if end - start >= 3600. { 46. } else { 0. };
        let reserve = if compact { 296. } else { 399. } + extra;
        ui.spacing_mut().slider_width = (ui.available_width() - reserve).max(65.);
        let response = slider(
            ui,
            Slider::new(&mut cursor, start..=end)
                .show_value(false)
                .smart_aim(false),
        );
        response.widget_info(|| WidgetInfo::slider(true, cursor, "Playback position in recording"));
        if response.changed() || response.drag_started() {
            let resume = self.scrubbing.map_or(playing, |(_, resume)| resume);
            self.player.pause();
            self.scrubbing = Some((cursor, resume));
        }
        if !response.dragged()
            && let Some((at, resume)) = self.scrubbing.take()
        {
            self.seek(at, resume);
        }
        ui.label(mono(format!(
            "{} / {}",
            timecode(cursor - start),
            timecode(end - start)
        )))
        .on_hover_text(format!("In recording: {}", timecode(cursor)));
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            ui.checkbox(&mut self.prefs.loop_playback, "Loop")
                .on_hover_text("Repeat this range (L)");
            let track = self.preview_track();
            let sound = if track.is_none() {
                "Silent"
            } else if !self.player.sound_note.is_empty() {
                "No audio"
            } else if self.prefs.volume <= 0. {
                "Unmute"
            } else {
                "Mute"
            };
            if !compact && track.is_some() {
                ui.spacing_mut().slider_width = 72.;
                let response = slider(
                    ui,
                    Slider::new(&mut self.prefs.volume, 0. ..=1.).show_value(false),
                );
                response.widget_info(|| {
                    WidgetInfo::slider(true, self.prefs.volume as f64, "Preview volume")
                });
            }
            let hint = if !self.player.sound_note.is_empty() {
                self.player.sound_note.clone()
            } else if let Some(track) = track {
                format!(
                    "Preview volume for track {}. Does not change the export.",
                    track + 1
                )
            } else {
                "No preview audio for this selection.".into()
            };
            if ui
                .add_enabled(
                    track.is_some(),
                    Button::new(sound).frame_when_inactive(false),
                )
                .on_hover_text(hint)
                .clicked()
            {
                self.prefs.volume = if self.prefs.volume > 0. { 0. } else { 0.75 };
            }
        });
    }

    fn table(&mut self, ui: &mut Ui) {
        let total = self.scan.as_ref().map_or(0, |scan| scan.clips.len());
        if total == 0 {
            self.empty_table(ui);
            return;
        }
        let rect = ui.max_rect();
        let header = band(rect, rect.top(), TABLE_TITLE, EDGE);
        region(ui, "filter", header, horizontal(), |ui| {
            ui.add_enabled_ui(self.draft.is_none(), |ui| self.filters(ui, total));
        });
        let columns = band(rect, header.bottom(), COLUMNS, 0.);
        let body = Rect::from_min_max(columns.left_bottom(), rect.right_bottom());
        let multi = self.scan.as_ref().is_some_and(|scan| scan.files > 1);
        let layout = Columns::new(rect.width() - 13., multi);
        ui.painter().rect_filled(columns, 0., RAISED);
        layout.header(ui, columns);
        if self.visible.is_empty() {
            region(
                ui,
                "no-results",
                body.shrink(14.),
                Layout::top_down(Align::Min),
                |ui| {
                    ui.label("No clips match the current filters.");
                    if ui.button("Clear filters").clicked() {
                        self.search.clear();
                        self.kept_only = false;
                        self.filter();
                    }
                },
            );
            return;
        }
        region(ui, "rows", body, Layout::top_down(Align::Min), |ui| {
            ui.spacing_mut().item_spacing.y = 0.;
            let mut scroll = ScrollArea::vertical()
                .id_salt("highlights")
                .auto_shrink([false, false]);
            if self.scroll_to_selection {
                if let Some(index) = self.visible.iter().position(|i| Some(*i) == self.selected) {
                    scroll = scroll.vertical_scroll_offset(row_offset(
                        index,
                        self.visible.len(),
                        body.height(),
                    ));
                }
                self.scroll_to_selection = false;
            }
            let mut select = None;
            let mut toggle = None;
            let selectable = self.draft.is_none();
            let editable = !self.reviewing_locked() && selectable;
            let scan = self.scan.as_ref().unwrap();
            scroll.show_rows(ui, ROW, self.visible.len(), |ui, rows| {
                for row in rows {
                    let index = self.visible[row];
                    let clip = &scan.clips[index];
                    let current = Some(index) == self.selected;
                    let (rect, _) =
                        ui.allocate_exact_size(vec2(ui.available_width(), ROW), Sense::hover());
                    let id = ui.id().with((&scan.id, index));
                    let keep_cell = band(rect, rect.top(), ROW, 0.);
                    let keep_cell = Rect::from_min_size(keep_cell.min, vec2(56., ROW));
                    let main = Rect::from_min_max(keep_cell.right_top(), rect.max);
                    let r = if selectable {
                        ui.interact(main, id, Sense::click())
                            .on_hover_cursor(CursorIcon::PointingHand)
                    } else {
                        ui.interact(main, id, Sense::hover())
                    };
                    let check = ui.interact(
                        keep_cell,
                        id.with("keep"),
                        if editable {
                            Sense::click()
                        } else {
                            Sense::hover()
                        },
                    );
                    r.widget_info(|| {
                        WidgetInfo::selected(
                            WidgetType::SelectableLabel,
                            selectable,
                            current,
                            format!(
                                "Clip {}: {}, {} to {}, score {}",
                                index + 1,
                                clip_title(clip),
                                timecode(clip.start),
                                timecode(clip.end),
                                clip.score
                            ),
                        )
                    });
                    check.widget_info(|| {
                        WidgetInfo::selected(
                            WidgetType::Checkbox,
                            editable,
                            clip.keep,
                            format!("Keep clip {}", index + 1),
                        )
                    });
                    layout.row(ui, rect, clip, current, r.hovered() || check.hovered());
                    keep_mark(ui, keep_cell, clip.keep, check.hovered() && editable);
                    if r.has_focus() || check.has_focus() {
                        ui.painter().rect_stroke(
                            if r.has_focus() { main } else { keep_cell },
                            3.,
                            Stroke::new(1., HOVER),
                            StrokeKind::Inside,
                        );
                    }
                    if r.clicked() {
                        select = Some(index);
                    }
                    if check.clicked() && editable {
                        toggle = Some(index);
                    }
                    r.on_hover_text(format!("{}\n{}", clip_title(clip), clip.evidence));
                    check.on_hover_text(if clip.keep {
                        "Remove from kept clips"
                    } else {
                        "Keep this clip"
                    });
                }
            });
            if let Some(index) = select {
                self.select(index, false);
            }
            if let Some(index) = toggle {
                self.toggle_keep(index);
            }
        });
    }

    fn filters(&mut self, ui: &mut Ui, total: usize) {
        let wide = ui.available_width() > 745.;
        let caption = ui.label(strong("Highlights"));
        ui.label(mono(if total == self.visible.len() {
            total.to_string()
        } else {
            format!("{}/{}", self.visible.len(), total)
        }));
        let width = (ui.available_width() - if wide { 352. } else { 249. }).clamp(96., 380.);
        let field = ui
            .add(
                TextEdit::singleline(&mut self.search)
                    .id_salt("search-clips")
                    .hint_text(if wide {
                        "Search clips, tags or speech"
                    } else {
                        "Search clips"
                    })
                    .desired_width(width)
                    .margin(Margin::symmetric(9, 7)),
            )
            .labelled_by(caption.id);
        if self.focus_search {
            field.request_focus();
            self.focus_search = false;
        }
        let mut changed = field.changed();
        field.on_hover_text("Search filenames, evidence, tags, notes and speech (Ctrl+F)");
        if !self.search.is_empty() && subtle(ui, "Clear").clicked() {
            self.search.clear();
            changed = true;
        }
        changed |= ui.checkbox(&mut self.kept_only, "Kept").changed();
        if wide {
            changed |= ui.checkbox(&mut self.top_scores, "Top first").changed();
        }
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            ui.menu_button("Actions", |ui| {
                for (caption, keep) in [("Keep all shown", true), ("Unkeep all shown", false)] {
                    if ui
                        .add_enabled(
                            !self.reviewing_locked() && !self.visible.is_empty(),
                            Button::new(caption),
                        )
                        .clicked()
                    {
                        self.set_visible_keep(keep);
                        ui.close();
                    }
                }
                if !wide {
                    changed |= ui
                        .checkbox(&mut self.top_scores, "Top scores first")
                        .changed();
                }
            });
        });
        if changed {
            self.filter();
        }
    }

    fn empty_table(&mut self, ui: &mut Ui) {
        Frame::new().inner_margin(20).show(ui, |ui| {
            if self.draft.is_some() {
                ui.label(strong("Manual range"));
                help(ui, "Move through the full recording, set start and end, then add the cut to your review.");
            } else if self.scan.is_some() {
                ui.label(strong("No highlights found"));
                help(ui, "Try a higher sensitivity, switch detection modes or choose a range yourself.");
                if ui.add_enabled(!self.reviewing_locked(), Button::new("Make a manual cut")).clicked() {
                    self.begin_manual(false);
                }
            } else {
                ui.label(strong(format!("{} selected", count(self.files.len(), "recording"))));
                help(ui, "Scan to find highlights, or make a manual cut from a recording.");
                ui.add_space(3.);
                let mut chosen = None;
                ScrollArea::vertical().id_salt("selected-files").show_rows(ui, 30., self.files.len(), |ui, range| {
                    for index in range {
                        let path = &self.files[index];
                        ui.horizontal(|ui| {
                            clipped(ui, label(path), ui.available_width() - 120.).on_hover_text(human_path(path));
                            if ui.add_enabled(!self.reviewing_locked(), Button::new("New cut")).clicked() {
                                chosen = Some(path.clone());
                            }
                        });
                    }
                });
                if let Some(path) = chosen {
                    self.manual_from(path);
                }
            }
        });
    }
}

struct Columns {
    start: f32,
    end: f32,
    duration: f32,
    score: f32,
    reason: f32,
    video: Option<f32>,
    right: f32,
}

impl Columns {
    fn new(width: f32, multi: bool) -> Self {
        let interval = if width >= 715. { 100. } else { 82. };
        let start = 62.;
        let end = start + interval;
        let duration = end + interval;
        let score = duration + if width >= 715. { 82. } else { 68. };
        let reason = score + 66.;
        let video = (multi && width - reason > 270.).then_some(reason + (width - reason) * 0.54);
        Self {
            start,
            end,
            duration,
            score,
            reason,
            video,
            right: width,
        }
    }

    fn header(&self, ui: &Ui, rect: Rect) {
        for (x, title) in [
            (14., "Keep"),
            (self.start, "Start"),
            (self.end, "End"),
            (self.duration, "Length"),
            (self.score, "Score"),
            (self.reason, "Why"),
        ] {
            paint_text(ui, rect, x, title, FontId::proportional(12.), MUTED);
        }
        if let Some(x) = self.video {
            paint_text(ui, rect, x, "Recording", FontId::proportional(12.), MUTED);
        }
    }

    fn row(&self, ui: &Ui, rect: Rect, clip: &Clip, current: bool, hovered: bool) {
        let background = if current {
            SELECTED
        } else if hovered {
            FIELD
        } else {
            GROUP
        };
        ui.painter().rect_filled(rect, 0., background);
        line(ui, rect.left(), rect.bottom() - 0.5, rect.width());
        if current {
            ui.painter().rect_filled(
                Rect::from_min_size(rect.min, vec2(3., rect.height())),
                0.,
                BLUE,
            );
        }
        let fg = if current {
            SELECTED_TEXT
        } else if clip.keep {
            SECONDARY
        } else {
            MUTED
        };
        for (x, text) in [
            (self.start, timecode(clip.start)),
            (self.end, timecode(clip.end)),
            (self.duration, format!("{:.1}s", clip.duration())),
            (
                self.score,
                if clip.engine == "Manual" {
                    "n/a".into()
                } else {
                    clip.score.to_string()
                },
            ),
        ] {
            paint_text(ui, rect, x, &text, FontId::monospace(13.), fg);
        }
        let end = self.video.unwrap_or(self.right) - 10.;
        let detail = if clip.tags.trim().is_empty() {
            clip.reason.clone()
        } else {
            format!("{}  ·  {}", clip.reason, clip.tags)
        };
        clipped_text(
            ui,
            rect,
            self.reason,
            end,
            &detail,
            if current { TEXT } else { fg },
        );
        if let Some(video) = self.video {
            clipped_text(ui, rect, video, self.right - 6., &label(&clip.source), fg);
        }
    }
}

fn fitted(rect: Rect, aspect: f32) -> Rect {
    let height = rect.height().min(rect.width() / aspect);
    Rect::from_center_size(rect.center(), vec2(height * aspect, height))
}

/// Compare the original and the actual crop without encoding another video.
/// A matching aspect or an expanded viewer gives the whole area to the result.
fn comparison_rects(rect: Rect, input: f32, output: f32, expanded: bool) -> (Option<Rect>, Rect) {
    let gap = 22.;
    let available = rect.shrink2(vec2(EDGE, 4.));
    let height = (available.height() - 25.).min((available.width() - gap) / (input + output));
    if expanded || (input - output).abs() < 0.01 || height * input.min(output).min(1.) < 62. {
        return (None, fitted(rect, output));
    }
    let width = height * (input + output) + gap;
    let left = rect.center().x - width * 0.5;
    let top = rect.center().y + (25. - height) * 0.5;
    let original = Rect::from_min_size(pos2(left, top), vec2(height * input, height));
    let target = Rect::from_min_size(
        pos2(original.right() + gap, top),
        vec2(height * output, height),
    );
    (Some(original), target)
}

fn paint_text(ui: &Ui, rect: Rect, x: f32, text: &str, font: FontId, color: Color32) {
    ui.painter().text(
        pos2(rect.left() + x, rect.center().y),
        Align2::LEFT_CENTER,
        text,
        font,
        color,
    );
}

fn clipped_text(ui: &Ui, rect: Rect, x: f32, end: f32, text: &str, color: Color32) {
    let mut job = egui::text::LayoutJob::simple_singleline(
        text.replace(['\n', '\r'], " "),
        FontId::proportional(13.),
        color,
    );
    job.wrap = egui::text::TextWrapping::truncate_at_width((end - x).max(1.));
    let galley = ui.painter().layout_job(job);
    ui.painter().galley(
        pos2(rect.left() + x, rect.center().y - galley.size().y * 0.5),
        galley,
        color,
    );
}

fn keep_mark(ui: &Ui, cell: Rect, selected: bool, hovered: bool) {
    let r = Rect::from_center_size(cell.center(), vec2(17., 17.));
    let painter = ui.painter();
    let accent = if hovered { HOVER } else { BLUE };
    if selected {
        painter.rect_filled(r, 4., accent);
        let p = r.center();
        painter.add(egui::Shape::line(
            vec![
                p + vec2(-4.5, -0.2),
                p + vec2(-1.3, 3.3),
                p + vec2(4.7, -3.5),
            ],
            Stroke::new(2., INK),
        ));
    } else {
        painter.rect_stroke(
            r,
            4.,
            Stroke::new(1.5, if hovered { HOVER } else { MUTED }),
            StrokeKind::Inside,
        );
    }
}

fn film_mark(ui: &Ui, rect: Rect) {
    let c = rect.center();
    let painter = ui.painter();
    let frame = Rect::from_center_size(c, vec2(45., 34.));
    painter.rect_stroke(frame, 5., Stroke::new(1.8, SECONDARY), StrokeKind::Inside);
    for dx in [-16., 16.] {
        for dy in [-9., 0., 9.] {
            painter.rect_filled(
                Rect::from_center_size(c + vec2(dx, dy), vec2(3., 4.)),
                0.7,
                MUTED,
            );
        }
    }
    painter.add(egui::Shape::convex_polygon(
        vec![c + vec2(-5., -7.), c + vec2(7., 0.), c + vec2(-5., 7.)],
        BLUE,
        Stroke::NONE,
    ));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crop_comparison_preserves_both_aspects_and_fits_the_compact_viewer() {
        let rect = Rect::from_min_size(pos2(319., 102.), vec2(600., 185.));
        for (input, output) in [(16. / 9., 9. / 16.), (9. / 16., 16. / 9.), (21. / 9., 1.)] {
            let (original, result) = comparison_rects(rect, input, output, false);
            let original = original.unwrap();
            assert!(original.right() < result.left());
            for (frame, aspect) in [(original, input), (result, output)] {
                assert!(frame.left() >= rect.left() && frame.right() <= rect.right());
                assert!(frame.top() - 23. >= rect.top() && frame.bottom() <= rect.bottom());
                assert!((frame.width() / frame.height() - aspect).abs() < 0.001);
            }
            let (hidden, expanded) = comparison_rects(rect, input, output, true);
            assert!(hidden.is_none());
            assert!(expanded.height() > result.height());
        }
        assert!(comparison_rects(rect, 1., 1., false).0.is_none());
    }

    #[test]
    fn navigating_the_table_keeps_whole_rows_under_the_header() {
        for height in [640., 720., 768., 840., 960., 1080.] {
            let space = height - 58. - 46.;
            let body = space
                - viewer_height(space, 0.59)
                - TITLE
                - TRANSPORT
                - SPLIT
                - TABLE_TITLE
                - COLUMNS;
            assert_eq!(body % ROW, 0.);
            for count in [1, 4, 7, 110] {
                for selected in 0..count {
                    let scroll = row_offset(selected, count, body);
                    assert_eq!(scroll % ROW, 0.);
                    let top = selected as f32 * ROW - scroll;
                    assert!(top >= 0. && top + ROW <= body);
                    assert!(scroll <= (count as f32 * ROW - body).max(0.));
                }
            }
        }
        assert_eq!(row_offset(2, 7, 4. * ROW), 0.);
    }

    #[test]
    fn default_split_shows_four_complete_rows_even_at_compact_height() {
        for height in [720., 840., 960.] {
            let space = height - 58. - 46.;
            let viewer = viewer_height(space, 0.59);
            let rows = (space - viewer - TITLE - TRANSPORT - SPLIT - TABLE_TITLE - COLUMNS) / ROW;
            assert!(viewer >= 240. && rows >= 4.);
        }
        assert_eq!(timecode(59.98), "01:00.0");
        assert_eq!(timecode(3600.06), "1:00:00.1");
    }
}
