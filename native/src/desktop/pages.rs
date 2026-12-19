use super::{Dialog, Notice, Page, Scheduler, Workbench, count, human_path, theme::*};
use clipper_core::{
    VERSION,
    assets::{self, Package},
    hardware::Codec,
    model::{Hardware, Mode},
    workflow::State,
};
use eframe::egui::{
    Align, Button, Color32, Frame, Label, Layout, Margin, RichText, ScrollArea, TextEdit, Ui, vec2,
};
use std::path::PathBuf;

fn page(ui: &mut Ui, id: &str, contents: impl FnOnce(&mut Ui)) {
    let margin = ((ui.available_width() - 1060.) / 2.).clamp(36., 120.) as i8;
    Frame::new()
        .inner_margin(Margin::symmetric(margin, 24))
        .show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.push_id(id, contents);
        });
}

fn heading(ui: &mut Ui, title: &str, detail: &str) {
    ui.label(RichText::new(title).font(bold(23.)));
    help(ui, detail);
    ui.add_space(10.);
}

fn stamp(iso: &str) -> String {
    if let Some(date) = iso.get(..16)
        && date.as_bytes().get(10) == Some(&b'T')
    {
        return date.replace('T', " ");
    }
    iso.chars().take(16).collect()
}

fn row_text(ui: &mut Ui, text: impl Into<String>, width: f32, color: Color32) {
    let text = text.into();
    slot_label(ui, width, 26., RichText::new(&text).size(13.).color(color)).on_hover_text(text);
}

impl Workbench {
    pub(super) fn library(&mut self, ui: &mut Ui) {
        page(ui, "library", |ui| {
            heading(
                ui,
                "Library",
                if self.show_archived {
                    "Restore an archived scan to review it again. Your videos and exports stay in place."
                } else {
                    "Scans and review notes on this PC. Opening a scan leaves your recordings in place."
                },
            );
            let enabled = !self.busy() && self.draft.is_none();
            ui.horizontal(|ui| {
                let input = ui.add(
                    TextEdit::singleline(&mut self.library_query)
                        .hint_text("Search scan names")
                        .desired_width(285.)
                        .margin(Margin::symmetric(10, 8)),
                );
                if self.focus_search {
                    input.request_focus();
                    self.focus_search = false;
                }
                if ui
                    .add_enabled(
                        !self.busy(),
                        eframe::egui::Checkbox::new(&mut self.show_archived, "Archived"),
                    )
                    .changed()
                {
                    self.library_query.clear();
                    self.refresh_catalog();
                }
                let total = if self.show_archived {
                    self.archived.scans.len()
                } else {
                    self.catalog.scans.len()
                };
                ui.label(small(count(total, "scan")));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if !self.show_archived
                        && ui
                            .add_enabled(enabled, Button::new("Import 0.9 library..."))
                            .clicked()
                    {
                        self.choose_import();
                    }
                    if ui
                        .add_enabled(!self.busy(), Button::new("Refresh"))
                        .clicked()
                    {
                        self.refresh_catalog();
                    }
                });
            });
            let catalog = if self.show_archived {
                &self.archived
            } else {
                &self.catalog
            };
            if !catalog.errors.is_empty() {
                ui.horizontal(|ui| {
                    ui.colored_label(
                        CAUTION,
                        format!("Could not read {}.", count(catalog.errors.len(), "record")),
                    );
                    if ui.button("Show errors").clicked() {
                        self.notice =
                            Notice::new("Some library records could not be read.", CAUTION);
                        self.notice.details.clone_from(&catalog.errors);
                        self.dialog = Some(Dialog::Details);
                    }
                });
            }
            if self.draft.is_some() {
                ui.colored_label(
                    CAUTION,
                    "Finish or cancel the cut in Review before opening another scan.",
                );
            }
            let query = self.library_query.trim().to_lowercase();
            let filtered = catalog
                .scans
                .iter()
                .filter(|item| query.is_empty() || item.title.to_lowercase().contains(&query))
                .collect::<Vec<_>>();
            ui.add_space(6.);
            ui.separator();
            if filtered.is_empty() {
                ui.add_space(28.);
                if !query.is_empty() {
                    ui.label(strong("No scans match that name"));
                    if ui.button("Clear search").clicked() {
                        self.library_query.clear();
                    }
                } else if !self.busy() && self.show_archived {
                    ui.heading("No archived scans");
                    help(ui, "Clear Archived to return to your library.");
                } else if !self.busy() {
                    ui.heading("Your first scan will appear here");
                    help(
                        ui,
                        "Open a recording in Review. You can also import a copy of your Clipper 0.9 library.json file.",
                    );
                    if ui.button("Go to Review").clicked() {
                        self.navigate(Page::Review);
                    }
                } else {
                    help(ui, "Reading the library...");
                }
                return;
            }
            let width = (ui.available_width() - 614.).max(160.);
            ui.horizontal(|ui| {
                row_text(ui, "Recording or folder", width, MUTED);
                for (title, w) in [
                    ("Updated (UTC)", 144.),
                    ("Files", 46.),
                    ("Clips", 46.),
                    ("Kept", 46.),
                    ("Exports", 65.),
                ] {
                    row_text(ui, title, w, MUTED);
                }
            });
            let mut open = None;
            let mut archive = None;
            let mut restore = None;
            ScrollArea::vertical()
                .id_salt("library-records")
                .auto_shrink([false, false])
                .show_rows(ui, 42., filtered.len(), |ui, range| {
                    for index in range {
                        let item = filtered[index];
                        ui.push_id((&item.id, item.revision), |ui| {
                            ui.horizontal(|ui| {
                                ui.set_min_height(42.);
                                let title = if item.imported {
                                    format!("{} (0.9)", item.title)
                                } else {
                                    item.title.clone()
                                };
                                let selected = !self.show_archived
                                    && self.scan.as_ref().is_some_and(|s| s.id == item.id);
                                row_text(ui, title, width, if selected { HOVER } else { TEXT });
                                row_text(ui, stamp(&item.updated), 144., SECONDARY);
                                for (n, w) in [
                                    (item.files, 46.),
                                    (item.count, 46.),
                                    (item.kept, 46.),
                                    (item.exported, 65.),
                                ] {
                                    row_text(ui, n.to_string(), w, SECONDARY);
                                }
                                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                    if self.show_archived {
                                        if ui.add_enabled(enabled, Button::new("Restore")).clicked()
                                        {
                                            restore = Some((item.id.clone(), item.revision));
                                        }
                                        return;
                                    }
                                    if ui
                                        .add_enabled(
                                            enabled,
                                            Button::new("Archive").frame_when_inactive(false),
                                        )
                                        .clicked()
                                    {
                                        archive = Some(Dialog::Archive(
                                            item.id.clone(),
                                            item.revision,
                                            item.title.clone(),
                                        ));
                                    }
                                    if ui.add_enabled(enabled, Button::new("Open")).clicked() {
                                        open = Some(item.id.clone());
                                    }
                                });
                            });
                        });
                        line(
                            ui,
                            ui.max_rect().left(),
                            ui.cursor().top() - 4.,
                            ui.available_width(),
                        );
                    }
                });
            if let Some(id) = open {
                self.open_scan(&id);
            }
            if let Some((id, revision)) = restore {
                self.restore(id, revision);
            }
            if archive.is_some() {
                self.dialog = archive;
            }
        });
    }

    pub(super) fn queue_page(&mut self, ui: &mut Ui) {
        page(ui, "queue", |ui| {
            heading(
                ui,
                "Queue",
                "Scans run one at a time while Clipper is open. Results go to Library without changing your current review.",
            );
            if !self.scheduler.problem.is_empty() {
                ui.colored_label(CAUTION, &self.scheduler.problem);
                if !self.busy() && ui.button("Reconnect to queue").clicked() {
                    let old = self.scheduler.queue.take();
                    drop(old);
                    self.scheduler = Scheduler::new(&self.profile);
                }
            }
            let Some(queue) = &self.scheduler.queue else {
                return;
            };
            let paused = queue.list.paused;
            let finished = queue
                .list
                .entries
                .iter()
                .any(|entry| entry.state == State::Finished);
            ui.horizontal(|ui| {
                if ui
                    .button(if paused {
                        "Resume queue"
                    } else {
                        "Pause queue"
                    })
                    .on_hover_text(
                        "Pausing stops folder checks and new jobs. The current job can finish.",
                    )
                    .clicked()
                {
                    let msg = if paused {
                        "Queue resumed"
                    } else {
                        "Queue paused after the active job"
                    };
                    self.update_queue(
                        |list| {
                            list.paused = !paused;
                            Ok(())
                        },
                        msg,
                    );
                }
                if ui
                    .add_enabled(finished, Button::new("Clear finished"))
                    .on_hover_text("Keep scans in Library.")
                    .clicked()
                {
                    self.update_queue(
                        |list| {
                            list.entries.retain(|item| item.state != State::Finished);
                            Ok(())
                        },
                        "Finished jobs removed from the queue",
                    );
                }
                if self.tools.is_none() {
                    ui.colored_label(CAUTION, "Waiting for FFmpeg");
                } else if paused {
                    ui.colored_label(CAUTION, "Paused");
                } else if let Some(game) = &self.scheduler.game {
                    ui.colored_label(CAUTION, format!("Game Guard: waiting for {game} to close"));
                } else {
                    ui.label(small(format!("{} pending", self.scheduler.count())));
                }
            });
            let mut action = None;
            section(ui, "Scans");
            let list = &self.scheduler.queue.as_ref().unwrap().list;
            if list.entries.is_empty() {
                help(
                    ui,
                    "Open footage in Review, choose scan settings, then click Queue.",
                );
            } else {
                ScrollArea::vertical()
                    .id_salt("jobs")
                    .max_height((ui.available_height() * 0.52).max(115.))
                    .auto_shrink([false, true])
                    .show_rows(ui, 42., list.entries.len(), |ui, rows| {
                        for i in rows {
                            let entry = &list.entries[i];
                            ui.push_id(entry.id, |ui| {
                                ui.horizontal(|ui| {
                                    ui.set_min_height(42.);
                                    let enabled = !self.busy() && self.draft.is_none();
                                    let (name, color) = match entry.state {
                                        State::Waiting => ("Waiting", SECONDARY),
                                        State::Running => ("Running", HOVER),
                                        State::Finished => ("Finished", OK),
                                        State::Stopped => ("Cancelled", CAUTION),
                                        State::Failed => ("Failed", ERROR),
                                    };
                                    row_text(ui, name, 82., color);
                                    let w = (ui.available_width() - 545.).max(120.);
                                    row_text(ui, entry.request.name(), w, TEXT);
                                    row_text(
                                        ui,
                                        entry.request.settings.mode.label(),
                                        98.,
                                        SECONDARY,
                                    );
                                    let detail = if entry.detail.is_empty() {
                                        format!("{} UTC", stamp(&entry.added))
                                    } else {
                                        entry.detail.clone()
                                    };
                                    row_text(ui, detail, 192., MUTED);
                                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                        if entry.state != State::Running
                                            && subtle(ui, "Remove").clicked()
                                        {
                                            action = Some(QueueAction::Remove(entry.id));
                                        }
                                        if entry.state == State::Finished
                                            && ui
                                                .add_enabled(enabled, Button::new("Open"))
                                                .clicked()
                                        {
                                            action = Some(QueueAction::Open(entry.scan_id.clone()));
                                        }
                                        if matches!(entry.state, State::Failed | State::Stopped) {
                                            if ui.button("Retry").clicked() {
                                                action = Some(QueueAction::Retry(entry.id));
                                            }
                                            if subtle(ui, "Details").clicked() {
                                                action = Some(QueueAction::Details(
                                                    entry.detail.clone(),
                                                ));
                                            }
                                        }
                                    });
                                });
                            });
                        }
                    });
            }
            section(ui, "Watched folders");
            help(
                ui,
                "Only new or changed recordings enter the queue. Existing files form a starting list. New files must stay unchanged for 15 seconds.",
            );
            ui.horizontal(|ui| {
                let mode = self.prefs.detection.mode;
                if ui.add_enabled(mode != Mode::Server, Button::new("Watch folder...")).clicked() {
                    action = Some(QueueAction::Watch);
                }
                if mode == Mode::Server {
                    help(ui, "Choose Quick scan or AI director in Review before adding a folder.");
                } else {
                    help(ui, format!("New folders use your current {} settings. Remove and add a folder again to change its settings.", mode.label()));
                }
            });
            ScrollArea::vertical().id_salt("watches").show(ui, |ui| {
                for watch in &list.watches {
                    ui.horizontal(|ui| {
                        let w = ui.available_width() - 370.;
                        row_text(ui, human_path(&watch.folder), w, TEXT);
                        row_text(ui, watch.settings.mode.label(), 100., SECONDARY);
                        let (text, color) = if !watch.issue.is_empty() {
                            (watch.issue.as_str(), ERROR)
                        } else if paused {
                            ("Paused", CAUTION)
                        } else if watch.initializing() {
                            ("Reading existing files", MUTED)
                        } else {
                            ("Watching", OK)
                        };
                        row_text(ui, text, 140., color);
                        if subtle(ui, "Remove").clicked() {
                            action = Some(QueueAction::Unwatch(watch.folder.clone()));
                        }
                    });
                }
            });
            if let Some(action) = action {
                self.queue_action(action);
            }
        });
    }

    fn queue_action(&mut self, action: QueueAction) {
        match action {
            QueueAction::Open(id) => self.open_scan(&id),
            QueueAction::Retry(id) => self.update_queue(
                |list| {
                    let entry = list.entry(id)?;
                    entry.state = State::Waiting;
                    entry.attempts = 0;
                    entry.detail.clear();
                    Ok(())
                },
                "Scan queued again",
            ),
            QueueAction::Remove(id) => self.update_queue(
                |list| {
                    list.entries
                        .retain(|entry| entry.id != id || entry.state == State::Running);
                    Ok(())
                },
                "Scan removed from the queue",
            ),
            QueueAction::Unwatch(folder) => self.update_queue(
                |list| {
                    list.watches.retain(|w| !w.same_folder(&folder));
                    Ok(())
                },
                "Folder removed. Existing scans are unchanged.",
            ),
            QueueAction::Details(detail) => {
                self.notice = Notice::new("Queued scan stopped", CAUTION);
                self.notice.details.push(detail);
                self.dialog = Some(Dialog::Details);
            }
            QueueAction::Watch => {
                let deps = self.display_packages();
                if self.download_size(&deps) > 0 {
                    self.dialog = Some(Dialog::Setup(deps));
                    return;
                }
                let settings = self.prefs.detection.clone();
                let exclude = self.prefs.export.folder.clone();
                if let Some(folder) = rfd::FileDialog::new()
                    .set_title("Watch this folder for new recordings")
                    .pick_folder()
                {
                    self.update_queue(
                        |list| list.watch(folder, settings, exclude),
                        "Folder added. Reading existing recordings.",
                    );
                }
            }
        }
    }

    pub(super) fn hardware_page(&mut self, ui: &mut Ui) {
        page(ui, "hardware", |ui| {
            heading(
                ui,
                "Hardware",
                "Test your drivers and manage optional downloads. Video encoding and AI processing use separate settings.",
            );
            ui.horizontal(|ui| {
                let title = if self.tools.is_none() {
                    "Set up FFmpeg"
                } else {
                    "Test hardware"
                };
                if primary(ui, title, 151., !self.busy()).clicked() {
                    self.diagnostics();
                }
                if ui
                    .add_enabled(!self.busy(), Button::new("Refresh components"))
                    .clicked()
                {
                    self.find_tools();
                    self.hardware = None;
                    if self.tools.is_some() {
                        self.notice = Notice::new("Component list refreshed", OK);
                    }
                }
                if let Some(tools) = &self.tools {
                    let path = human_path(&tools.ffmpeg);
                    ui.add(Label::new(small(&path)).truncate())
                        .on_hover_text(path);
                }
            });
            ScrollArea::vertical().id_salt("hardware-scroll").auto_shrink([false, false]).show(ui, |ui| {
                if self.tools.is_none() {
                    ui.add(Label::new(small(&self.tools_error).color(CAUTION)).wrap());
                }
                section(ui, "Video encoders");
                help(ui, "Clipper encodes three test frames per supported codec. A failed GPU export retries on CPU.");
                ui.horizontal(|ui| {
                    for (title, width) in [("Driver", 164.), ("H.264", 158.), ("HEVC", 158.)] {
                        row_text(ui, title, width, MUTED);
                    }
                });
                for hw in [Hardware::Amf, Hardware::Nvenc, Hardware::Qsv] {
                    ui.horizontal(|ui| {
                        row_text(ui, hw.label(), 164., TEXT);
                        for codec in [Codec::H264, Codec::Hevc] {
                            let probe = self.hardware.as_ref().and_then(|result| result.encoders.probes.iter()
                                .find(|p| p.encoder == codec.name(hw)));
                            let (label, color, detail) = match probe {
                                None => ("Not tested", MUTED, "Run Test hardware above."),
                                Some(p) if p.working => ("Ready", OK, p.encoder.as_str()),
                                Some(p) => ("Unavailable", CAUTION, p.detail.as_str()),
                            };
                            slot_label(ui, 158., 26., RichText::new(label).size(13.).color(color))
                                .on_hover_text(detail);
                        }
                    });
                }
                if let Some(result) = &self.hardware {
                    ui.collapsing("Encoder diagnostics", |ui| {
                        ui.add(Label::new(mono(human_path(&result.ffmpeg))).wrap().selectable(true));
                        for probe in &result.encoders.probes {
                            ui.label(strong(&probe.encoder));
                            let text = if probe.working { "Test passed" } else { probe.detail.as_str() };
                            ui.add(Label::new(small(text)).wrap().selectable(true));
                        }
                    });
                }
                section(ui, "AI devices");
                help(ui, "For Radeon, install the Vulkan runtime and choose Vulkan in Scan. AMD AMF is a separate option in Export.");
                match &self.hardware {
                    None => { help(ui, "Test hardware to list devices from installed Vulkan and CUDA runtimes."); }
                    Some(hw) => {
                        if hw.devices.is_empty() && hw.issues.is_empty() {
                            help(ui, "No GPU runtime found. Install the Vulkan or CUDA component below and test again.");
                        }
                        for device in &hw.devices {
                            ui.horizontal(|ui| {
                                row_text(ui, &device.id, 104., HOVER);
                                row_text(ui, &device.name, ui.available_width() - 284., TEXT);
                                ui.label(mono(format!("{} / {} MiB free", device.free_mib, device.total_mib)));
                            });
                        }
                        for issue in &hw.issues {
                            ui.add(Label::new(small(issue).color(CAUTION)).wrap());
                        }
                    }
                }
                section(ui, "Components");
                help(ui, "Found means the expected files are present. Check hashes or repair a component from its setup dialog. Download sizes exclude unpacked files.");
                let mut setup = None;
                let mut category = "";
                for (package, item) in &self.components {
                    let group = match package {
                        Package::Runtime(_) | Package::Ffmpeg => "Runtimes",
                        Package::Model(_) => "Vision and reaction models",
                        Package::Whisper | Package::Speech(_) => "Speech recognition",
                    };
                    if group != category {
                        category = group;
                        ui.add_space(5.);
                        ui.label(small(group));
                    }
                    ui.push_id(item.id, |ui| {
                        ui.horizontal(|ui| {
                            let width = ui.available_width() - 524.;
                            row_text(ui, &item.name, width, TEXT);
                            row_text(ui, assets::size(item.bytes), 92., SECONDARY);
                            let status = if item.shared { "From 0.9" } else if item.installed { "Found" } else { "Optional" };
                            row_text(ui, status, 84., if item.installed { OK } else { MUTED });
                            ui.hyperlink_to(item.license, item.terms);
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                let title = if item.installed { "Verify..." } else { "Set up..." };
                                if ui.add_enabled(!self.busy(), Button::new(title).min_size(vec2(92., 30.))).clicked() {
                                    setup = Some(*package);
                                }
                            });
                        });
                    });
                }
                if let Some(package) = setup {
                    self.dialog = Some(Dialog::Setup(vec![package]));
                }
                ui.add_space(20.);
            });
        });
    }

    pub(super) fn help_page(&mut self, ui: &mut Ui) {
        page(ui, "help", |ui| {
            heading(
                ui,
                "Help",
                &format!("Clipper {VERSION}  ·  Native Windows preview"),
            );
            ScrollArea::vertical().id_salt("help-scroll").show(ui, |ui| {
                ui.spacing_mut().item_spacing.x = 40.;
                ui.columns(2, |columns| {
                    let ui = &mut columns[0];
                    ui.spacing_mut().item_spacing.x = 8.;
                    ui.label(strong("Find and keep a moment"));
                    for step in [
                        "1. Drop a recording or folder into Review. Quick scan looks for audio and motion peaks. AI director looks at sampled frames.",
                        "2. Click Find highlights. Each scan is saved in Library. Check the evidence before relying on an AI suggestion.",
                        "3. Select a row to see a still frame. Space plays the clip. Trim clip adjusts its bounds. New cut creates a separate clip.",
                        "4. Mark the clips to keep. Export can save the current clip or every kept clip, even those hidden by a filter.",
                        "5. Choose a resized format to compare the crop with the original. Expand the viewer to see just the output framing.",
                        "6. Check Export audio. All audio tracks can include separate mic and chat streams. Select one to preview and export it, or choose No audio. Subtitles use the scan transcript.",
                    ] {
                        ui.add(Label::new(RichText::new(step).size(14.).color(SECONDARY)).wrap());
                        ui.add_space(4.);
                    }
                    section(ui, "Processing and privacy");
                    help(ui, "Managed models process your media on this PC. Optional setup downloads files. Local server mode sends sampled images and focus text to software you choose on this PC. Check where that software sends data.");
                    help(ui, "Game Guard checks process names to pause AI review and queued work. It cannot unload models owned by another server.");
                    section(ui, "Files and recovery");
                    help(ui, "Scans include file paths, notes and any transcripts. Import copies review data from 0.9. In Library, choose Archived to restore a scan. If a video moved, choose Locate original in its preview.");
                    ui.add(Label::new(mono(human_path(&self.profile.root))).wrap().selectable(true));
                    if ui.button("Open profile folder").clicked() {
                        self.reveal(self.profile.root.clone());
                    }
                    if !self.preferences_error.is_empty() {
                        ui.colored_label(CAUTION, &self.preferences_error);
                        help(ui, "Your original preferences.json is intact. Back it up and move it out of the profile folder before restarting to use new defaults.");
                    }
                    let ui = &mut columns[1];
                    ui.spacing_mut().item_spacing.x = 8.;
                    ui.label(strong("Keyboard shortcuts"));
                    for (keys, action) in [
                        ("Ctrl+O", "Open recordings"),
                        ("Ctrl+Shift+O", "Open a folder"),
                        ("Ctrl+Enter", "Start a scan"),
                        ("Ctrl+F", "Search clips or scans"),
                        ("Up / Down", "Previous or next clip"),
                        ("Space", "Play or pause"),
                        ("Left / Right", "Seek five seconds"),
                        ("T", "Trim selected clip"),
                        ("I / O", "Set start or end while editing"),
                        ("K", "Toggle keep"),
                        ("L", "Toggle loop"),
                        ("F", "Expand or restore the viewer"),
                        ("Ctrl+E", "Show export settings"),
                        ("Ctrl+S", "Save changes"),
                        ("F1", "Open Help"),
                        ("Esc", "Restore, return or cancel a cut"),
                    ] {
                        ui.horizontal(|ui| {
                            slot_label(ui, 125., 23., mono(keys));
                            ui.label(RichText::new(action).size(13.).color(SECONDARY));
                        });
                    }
                    ui.add_space(12.);
                    if ui.button("Back to Review").clicked() {
                        self.navigate(Page::Review);
                    }
                    ui.hyperlink_to("Project and source code", "https://github.com/hatermedia/clipper");
                });
            });
        });
    }
}

enum QueueAction {
    Open(String),
    Retry(u64),
    Remove(u64),
    Details(String),
    Watch,
    Unwatch(PathBuf),
}
