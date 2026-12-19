use super::{Dialog, Inspector, Notice, Page, Workbench, display_paths, human_path, theme::*};
use clipper_core::{
    VERSION,
    assets::{self, Package},
    model::clock,
};
use eframe::egui::{
    self, Align, Button, Color32, Context, Frame, Id, Key, Label, Layout, Margin, Modifiers,
    ProgressBar, RichText, ScrollArea, Stroke, Ui, ViewportCommand, vec2,
};

impl Workbench {
    pub(super) fn draw(&mut self, ctx: &Context) {
        let previous_track = self.preview_track();
        if !self.close_allowed
            && ctx.input(|input| input.viewport().close_requested())
            && (self.busy() || self.draft.is_some() || !self.flush())
        {
            ctx.send_viewport_cmd(ViewportCommand::CancelClose);
            self.dialog = Some(Dialog::Close);
        }
        if self.dialog.is_none() {
            self.shortcuts(ctx);
            let dropped = ctx.input(|i| {
                i.raw
                    .dropped_files
                    .iter()
                    .filter_map(|f| f.path.clone())
                    .collect::<Vec<_>>()
            });
            if !dropped.is_empty() {
                if self.busy() || self.draft.is_some() {
                    self.notice = Notice::new(
                        "Finish the current task before opening new recordings.",
                        CAUTION,
                    );
                } else {
                    self.choose_inputs(dropped);
                }
            }
        }

        if !self.expanded {
            egui::TopBottomPanel::top("navigation")
                .exact_height(58.)
                .frame(
                    Frame::new()
                        .fill(APP)
                        .inner_margin(Margin::symmetric(16, 6)),
                )
                .show(ctx, |ui| self.header(ui));
        }
        egui::TopBottomPanel::bottom("job-status")
            .exact_height(46.)
            .frame(
                Frame::new()
                    .fill(APP)
                    .inner_margin(Margin::symmetric(16, 6)),
            )
            .show(ctx, |ui| self.footer(ui));
        if self.page == Page::Review && !self.expanded {
            let max = (ctx.available_rect().width() - 606.).clamp(276., 500.);
            let rail = egui::SidePanel::left("inspector")
                .default_width(self.prefs.inspector_width.clamp(276., max))
                .width_range(276. ..=max)
                .resizable(true)
                .frame(Frame::new().fill(PANEL))
                .show(ctx, |ui| self.inspector(ui));
            self.prefs.inspector_width = rail.response.rect.width().clamp(276., max);
        }
        if previous_track != self.preview_track() {
            self.player.sound_note.clear();
            if self.player.playing() {
                self.seek(self.player.position, true);
            }
        }
        egui::CentralPanel::default()
            .frame(Frame::new().fill(GROUP))
            .show(ctx, |ui| match self.page {
                Page::Review => self.review(ui),
                Page::Library => self.library(ui),
                Page::Queue => self.queue_page(ui),
                Page::Hardware => self.hardware_page(ui),
                Page::Help => self.help_page(ui),
            });
        if ctx.input(|i| !i.raw.hovered_files.is_empty()) {
            let painter =
                ctx.layer_painter(egui::LayerId::new(egui::Order::Foreground, Id::new("drop")));
            let rect = ctx.content_rect().shrink(8.);
            painter.rect_filled(rect, 7., Color32::from_black_alpha(212));
            painter.rect_stroke(rect, 7., Stroke::new(2., BLUE), egui::StrokeKind::Inside);
            let message = if self.busy() || self.draft.is_some() {
                "Finish the current task before dropping footage"
            } else {
                "Drop to open recordings"
            };
            painter.text(
                rect.center(),
                egui::Align2::CENTER_CENTER,
                message,
                bold(21.),
                TEXT,
            );
        }
        self.dialog(ctx);
    }

    fn header(&mut self, ui: &mut Ui) {
        ui.horizontal_centered(|ui| {
            ui.image((self.mark.id(), vec2(34., 34.)));
            ui.label(
                RichText::new("CLIPPER")
                    .font(bold(17.))
                    .extra_letter_spacing(1.2),
            );
            ui.label(small(VERSION.replace("-preview.", " preview ")));
            ui.add_space(15.);
            let n = self.scheduler.count();
            let queue = if n > 0 {
                format!("Queue  {n}")
            } else {
                "Queue".into()
            };
            for (page, title) in [
                (Page::Review, "Review"),
                (Page::Library, "Library"),
                (Page::Queue, &queue),
            ] {
                if tab(ui, title, self.page == page, 75.).clicked() {
                    self.navigate(page);
                }
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if self.page == Page::Review
                    && self.scan.as_ref().is_some_and(|s| !s.clips.is_empty())
                    && self.draft.is_none()
                    && self.inspector != Inspector::Export
                {
                    let title = format!("Export   ·   {} kept", self.scan.as_ref().unwrap().kept());
                    if primary(ui, &title, 133., true)
                        .on_hover_text("Open export settings (Ctrl+E)")
                        .clicked()
                    {
                        self.inspector = Inspector::Export;
                    }
                    ui.add_space(7.);
                }
                if tab(ui, "Help", self.page == Page::Help, 54.)
                    .on_hover_text("Help and keyboard shortcuts (F1)")
                    .clicked()
                {
                    self.navigate(Page::Help);
                }
                if tab(ui, "Hardware", self.page == Page::Hardware, 86.)
                    .on_hover_text("Check encoders and local AI runtimes")
                    .clicked()
                {
                    self.navigate(Page::Hardware);
                }
            });
        });
    }

    fn footer(&mut self, ui: &mut Ui) {
        ui.horizontal_centered(|ui| {
            if let Some(task) = &self.task {
                let (progress, message) = task.progress();
                let label = if message.is_empty() {
                    task.title.clone()
                } else {
                    format!("{}  ·  {message}", task.title)
                };
                let width = (ui.available_width() - 420.).max(100.);
                slot_label(ui, width, 25., label.clone()).on_hover_text(&label);
                ui.add(
                    ProgressBar::new(progress)
                        .desired_width(188.)
                        .desired_height(6.)
                        .fill(BLUE),
                );
                ui.label(mono(format!("{:>3}%", (progress * 100.).round() as u8)));
                ui.label(mono(clock(task.started.elapsed().as_secs_f64())));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    let stopping = task.stop.cancelled();
                    if ui
                        .add_enabled(
                            !stopping,
                            Button::new(if stopping { "Stopping..." } else { "Cancel" }),
                        )
                        .clicked()
                    {
                        task.stop.cancel();
                    }
                });
            } else if !self.save_error.is_empty() {
                slot_label(
                    ui,
                    ui.available_width() - 380.,
                    25.,
                    RichText::new(format!("Unsaved edits: {}", self.save_error)).color(ERROR),
                )
                .on_hover_text(&self.save_error);
                if !self.notice.details.is_empty() && subtle(ui, "Details").clicked() {
                    self.dialog = Some(Dialog::Details);
                }
                if ui.button("Retry").clicked() {
                    self.flush();
                }
                if ui.button("Save a copy").clicked() {
                    self.save_copy();
                }
                if subtle(ui, "Discard").clicked() {
                    self.dialog = Some(Dialog::Discard);
                }
            } else if self.page == Page::Review
                && let Some(draft) = &self.draft
            {
                let (message, color) = match draft.check() {
                    Ok(()) => ("Ctrl+S to save the range  ·  Esc to cancel", SECONDARY),
                    Err(_) => ("Check the start and end times before saving.", CAUTION),
                };
                if self.expanded {
                    ui.label(small("Press F to return to the range controls."));
                } else {
                    ui.label(RichText::new(message).color(color).size(13.));
                }
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    ui.label(small("Unsaved range"));
                });
            } else {
                let reserve = if self.notice.folder.is_some() {
                    225.
                } else {
                    170.
                };
                let title = &self.notice.title;
                slot_label(
                    ui,
                    ui.available_width() - reserve,
                    25.,
                    RichText::new(title).size(13.).color(self.notice.color),
                )
                .on_hover_text(title);
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if let Some(path) = &self.notice.folder
                        && ui.button("Open folder").clicked()
                    {
                        self.reveal(path.clone());
                    }
                    if !self.notice.details.is_empty() {
                        if subtle(ui, "Details").clicked() {
                            self.dialog = Some(Dialog::Details);
                        }
                    } else if self.dirty_since.is_some() {
                        ui.label(small("Saving edits..."));
                    } else if self.scan.is_some() {
                        ui.label(small("Saved in Library"));
                    } else if self.tools.is_some() {
                        ui.label(small("FFmpeg ready"));
                    }
                });
            }
        });
    }

    fn shortcuts(&mut self, ctx: &Context) {
        if egui::Popup::is_any_open(ctx) {
            return;
        }
        let key = |mods, key| ctx.input_mut(|i| i.consume_key(mods, key));
        if key(Modifiers::NONE, Key::F1) {
            self.navigate(Page::Help);
        }
        if key(Modifiers::COMMAND, Key::F)
            && (self.page == Page::Library
                || (self.page == Page::Review
                    && self.draft.is_none()
                    && self.scan.as_ref().is_some_and(|s| !s.clips.is_empty())))
        {
            self.expanded = false;
            self.focus_search = true;
        }
        if key(Modifiers::COMMAND, Key::S) {
            if self.page == Page::Review && self.draft.is_some() {
                if self.draft.as_ref().is_some_and(|d| d.check().is_ok()) {
                    self.save_manual();
                }
            } else {
                self.flush();
            }
            self.persist_settings();
        }
        if ctx.wants_keyboard_input() {
            return;
        }
        if key(Modifiers::NONE, Key::Escape) {
            if self.expanded {
                self.expanded = false;
            } else if self.page != Page::Review {
                self.navigate(Page::Review);
            } else if self.draft.is_some() {
                self.cancel_manual();
            }
        }
        if self.draft.is_none() {
            if key(Modifiers::COMMAND | Modifiers::SHIFT, Key::O) {
                self.pick(true, false);
            } else if key(Modifiers::COMMAND, Key::O) {
                self.pick(false, false);
            }
        }
        if self.page != Page::Review {
            return;
        }
        if key(Modifiers::COMMAND, Key::Enter) {
            self.run_scan(false);
        }
        if key(Modifiers::COMMAND, Key::E)
            && self.draft.is_none()
            && self.scan.as_ref().is_some_and(|s| !s.clips.is_empty())
        {
            self.expanded = false;
            self.inspector = Inspector::Export;
        }
        if key(Modifiers::NONE, Key::Space) {
            self.play_pause();
        }
        if key(Modifiers::NONE, Key::ArrowLeft) {
            self.seek(self.player.position - 5., self.player.playing());
        } else if key(Modifiers::NONE, Key::ArrowRight) {
            self.seek(self.player.position + 5., self.player.playing());
        }
        if key(Modifiers::NONE, Key::ArrowDown) {
            self.step(1);
        } else if key(Modifiers::NONE, Key::ArrowUp) {
            self.step(-1);
        }
        if key(Modifiers::NONE, Key::K)
            && let Some(i) = self.selected
        {
            self.toggle_keep(i);
        }
        if key(Modifiers::NONE, Key::T) {
            self.begin_trim();
        }
        if self.draft.is_some() {
            if key(Modifiers::NONE, Key::I) {
                self.set_boundary(true);
            } else if key(Modifiers::NONE, Key::O) {
                self.set_boundary(false);
            }
        }
        if key(Modifiers::NONE, Key::L) {
            self.prefs.loop_playback = !self.prefs.loop_playback;
        }
        if key(Modifiers::NONE, Key::F) && self.video().is_some() {
            self.expanded = !self.expanded;
        }
    }

    fn dialog(&mut self, ctx: &Context) {
        let Some(dialog) = self.dialog.take() else {
            return;
        };
        let shown = egui::Modal::new(Id::new("confirmation"))
            .frame(Frame::window(&ctx.style()).inner_margin(22))
            .show(ctx, |ui| {
                ui.set_width(480.);
                match &dialog {
                    Dialog::Details => {
                        ui.heading("Activity details");
                        ScrollArea::vertical().max_height(340.).show(ui, |ui| {
                            ui.add(Label::new(&self.notice.title).wrap().selectable(true));
                            ui.separator();
                            for message in &self.notice.details {
                                ui.add(Label::new(display_paths(message)).wrap().selectable(true));
                                ui.add_space(5.);
                            }
                        });
                        ui.button("Close").clicked()
                    }
                    Dialog::Setup(packages) => self.setup_dialog(ui, packages),
                    Dialog::Archive(id, revision, name) => {
                        ui.heading("Archive this scan?");
                        ui.label(name);
                        help(ui, "Restore this scan from Archived in Library at any time. Original videos and exported clips stay where they are.");
                        let (archive, cancel) = pair(ui, "Move to archive", "Cancel");
                        if archive {
                            self.archive(id, *revision);
                        }
                        archive || cancel
                    }
                    Dialog::Relink(index, old, path) => {
                        ui.heading("Use this recording in a new scan?");
                        help(ui, "Choose the same recording at its new location. Clipper checks available file size, resolution and duration. These checks cannot identify the footage for you.");
                        ScrollArea::vertical().max_height(180.).show(ui, |ui| {
                            field(ui, "Previous location");
                            ui.add(Label::new(mono(human_path(old))).wrap().selectable(true));
                            field(ui, "New location");
                            ui.add(Label::new(mono(human_path(path))).wrap().selectable(true));
                        });
                        ui.separator();
                        ui.label("All clips from this recording will point to the new file in a separate copy. The original scan stays in Library.");
                        let (save, cancel) = pair(ui, "Check and save a copy", "Cancel");
                        if save {
                            self.relink(*index, path.clone());
                        }
                        save || cancel
                    }
                    Dialog::Close => {
                        ui.heading("Close Clipper?");
                        if self.busy() {
                            ui.label("This stops the current task. Completed exports are kept. An unfinished queued scan can resume on the next launch.");
                        }
                        if self.draft.is_some() {
                            ui.label("The start and end times you are editing have not been saved.");
                        }
                        if !self.save_error.is_empty() || self.dirty_since.is_some() {
                            ui.colored_label(CAUTION, "Closing can discard unsaved changes. Return to Review to save them first.");
                        }
                        let (close, cancel) = pair(ui, "Stop and close", "Stay in Clipper");
                        if close {
                            self.close_allowed = true;
                            ctx.send_viewport_cmd(ViewportCommand::Close);
                        }
                        close || cancel
                    }
                    Dialog::Discard => {
                        ui.heading("Discard unsaved edits?");
                        ui.label("This closes the review without saving your recent changes. You can reopen the last saved version in Library.");
                        let (discard, cancel) = pair(ui, "Discard changes", "Keep editing");
                        if discard {
                            self.dirty_since = None;
                            self.save_error.clear();
                            self.clear_review();
                            self.navigate(Page::Library);
                        }
                        discard || cancel
                    }
                }
            });
        if !shown.inner && !shown.should_close() {
            self.dialog = Some(dialog);
        }
    }

    fn setup_dialog(&mut self, ui: &mut Ui, packages: &[Package]) -> bool {
        ui.heading("Set up local components");
        let items = packages
            .iter()
            .map(|p| p.status(&self.profile))
            .collect::<Vec<_>>();
        let missing: u64 = items
            .iter()
            .filter(|item| !item.installed)
            .map(|item| item.bytes)
            .sum();
        let total: u64 = items.iter().map(|item| item.bytes).sum();
        help(
            ui,
            "Review the licenses before installing. Clipper verifies each file. You can cancel a download and resume it later.",
        );
        if cfg!(windows)
            && packages
                .iter()
                .any(|p| matches!(p, Package::Runtime(_) | Package::Whisper))
        {
            ui.horizontal_wrapped(|ui| {
                ui.label(small("AI tools require"));
                ui.hyperlink_to(
                    "Microsoft Visual C++ Redistributable (x64)",
                    "https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist",
                );
            });
        }
        ScrollArea::vertical().max_height(264.).show(ui, |ui| {
            for item in items {
                ui.separator();
                ui.horizontal(|ui| {
                    ui.label(strong(&item.name));
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        ui.label(mono(assets::size(item.bytes)));
                    });
                });
                ui.horizontal_wrapped(|ui| {
                    ui.hyperlink_to(item.license, item.terms);
                    ui.label(small(item.source));
                    ui.label(small(if item.shared {
                        "Found in Clipper 0.9 · read only"
                    } else if item.installed {
                        "Installed · will verify"
                    } else {
                        "Download required"
                    }));
                });
            }
        });
        ui.separator();
        if missing == 0 {
            help(
                ui,
                format!(
                    "A repair only downloads failed components, up to {}.",
                    assets::size(total)
                ),
            );
        } else if missing < total {
            help(
                ui,
                format!(
                    "New downloads: {}. Up to {} including repairs. Allow extra space to unpack.",
                    assets::size(missing),
                    assets::size(total)
                ),
            );
        } else {
            help(
                ui,
                format!(
                    "New downloads: {}. Allow extra space to unpack and verify.",
                    assets::size(missing)
                ),
            );
        }
        let mut done = false;
        ui.horizontal(|ui| {
            let can_install = cfg!(all(windows, target_arch = "x86_64"));
            let label = if missing == 0 {
                "Verify and repair"
            } else {
                "Download and install"
            };
            if primary(ui, label, 180., can_install && !self.busy()).clicked() {
                self.configure(packages.to_vec(), false);
                done = true;
            }
            if missing == 0
                && ui
                    .add_enabled(!self.busy(), Button::new("Verify only"))
                    .clicked()
            {
                self.configure(packages.to_vec(), true);
                done = true;
            }
            if subtle(ui, "Cancel").clicked() {
                done = true;
            }
        });
        if !cfg!(all(windows, target_arch = "x86_64")) {
            ui.colored_label(CAUTION, "Automatic setup is available on Windows x64. Install FFmpeg separately on this platform.");
        }
        done
    }

    pub(super) fn choose_import(&mut self) {
        let mut dialog = rfd::FileDialog::new()
            .set_title("Import a Clipper 0.9 library")
            .add_filter("Clipper library", &["json"]);
        if let Some(file) = self.profile.legacy_library().filter(|p| p.is_file())
            && let Some(dir) = file.parent()
        {
            dialog = dialog.set_directory(dir).set_file_name("library.json");
        }
        if let Some(file) = dialog.pick_file() {
            self.import(file);
        }
    }
}
