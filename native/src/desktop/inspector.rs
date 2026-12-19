use super::{
    Dialog, Inspector, Notice, Outcome, Workbench, human_path, review::timecode, theme::*,
};
use clipper_core::{
    ai,
    assets::{self, Package},
    export,
    model::{
        Compute, Detection, Export, Format, Framing, Hardware, Mode, NAME_TEMPLATE, Scan, Speech,
        Vision, label,
    },
};
use eframe::egui::{
    self, Align, Button, DragValue, Label, Layout, Margin, Rect, RichText, ScrollArea, Slider,
    TextEdit, Ui, pos2, vec2,
};

impl Workbench {
    pub(super) fn inspector(&mut self, ui: &mut Ui) {
        let bounds = ui.max_rect();
        ui.set_min_width(bounds.width());
        let x = bounds.left() + EDGE;
        let right = bounds.right() - EDGE;
        let has_clips = self
            .scan
            .as_ref()
            .is_some_and(|scan| !scan.clips.is_empty());
        let manual = self.draft.is_some();
        let editing = self.draft.as_ref().and_then(|draft| draft.editing);
        let header = Rect::from_min_max(pos2(x, bounds.top()), pos2(right, bounds.top() + 52.));
        region(
            ui,
            "inspector-tabs",
            header,
            Layout::left_to_right(Align::Center),
            |ui| {
                if let Some(index) = editing {
                    ui.heading(format!("Trim clip {:02}", index + 1));
                } else if manual {
                    ui.heading("Manual cut");
                } else if has_clips {
                    ui.spacing_mut().item_spacing.x = 4.;
                    let width = (header.width() - 8.) / 3.;
                    for (view, name) in [
                        (Inspector::Scan, "Scan"),
                        (Inspector::Details, "Clip"),
                        (Inspector::Export, "Export"),
                    ] {
                        if tab(ui, name, self.inspector == view, width).clicked() {
                            self.inspector = view;
                        }
                    }
                } else {
                    ui.heading(if self.paths.is_empty() {
                        "Scan settings"
                    } else {
                        "Footage"
                    });
                }
            },
        );
        line(ui, bounds.left(), header.bottom(), bounds.width());
        let footer_height = if manual || self.inspector == Inspector::Scan && !self.paths.is_empty()
        {
            64.
        } else if self.inspector == Inspector::Export {
            88.
        } else if self.inspector == Inspector::Details {
            64.
        } else {
            0.
        };
        let bottom = bounds.bottom() - footer_height;
        let main = Rect::from_min_max(pos2(x, header.bottom() + 1.), pos2(right + 12., bottom));
        region(
            ui,
            "inspector-scroll",
            main,
            Layout::top_down(Align::Min),
            |ui| {
                ScrollArea::vertical()
                    .id_salt(("inspector", self.inspector as u8, manual))
                    .auto_shrink([false, false])
                    .show(ui, |ui| {
                        ui.set_width((right - x).min(ui.available_width()));
                        ui.add_space(14.);
                        if manual {
                            self.range_editor(ui);
                        } else {
                            match self.inspector {
                                Inspector::Scan => self.scan_settings(ui, has_clips),
                                Inspector::Details => self.clip_details(ui),
                                Inspector::Export => self.export_settings(ui),
                            }
                        }
                        ui.add_space(16.);
                    });
            },
        );
        if footer_height > 0. {
            line(ui, bounds.left(), bottom, bounds.width());
            let action = Rect::from_min_max(pos2(x, bottom), pos2(right, bounds.bottom()));
            region(
                ui,
                "inspector-action",
                action,
                Layout::top_down(Align::Min),
                |ui| {
                    ui.add_space(13.);
                    if manual {
                        ui.horizontal(|ui| {
                            let width = ui.available_width() - 96.;
                            let valid = self.draft.as_ref().is_some_and(|d| d.check().is_ok());
                            let action = if editing.is_some() {
                                "Save trim"
                            } else {
                                "Add cut"
                            };
                            if primary(ui, action, width, valid && !self.reviewing_locked())
                                .clicked()
                            {
                                self.save_manual();
                            }
                            if subtle(ui, "Cancel").clicked() {
                                self.cancel_manual();
                            }
                        });
                    } else {
                        match self.inspector {
                            Inspector::Scan => self.scan_action(ui),
                            Inspector::Details => self.keep_action(ui),
                            Inspector::Export => self.export_action(ui),
                        }
                    }
                },
            );
        }
    }

    fn scan_settings(&mut self, ui: &mut Ui, has_clips: bool) {
        if !self.paths.is_empty() {
            if has_clips {
                ui.label(strong("Footage"));
            }
            let name = self.request().name();
            let tooltip = self
                .paths
                .iter()
                .take(10)
                .map(|p| human_path(p))
                .collect::<Vec<_>>()
                .join("\n");
            ui.add(Label::new(name).truncate()).on_hover_text(tooltip);
            ui.horizontal(|ui| {
                ui.add_enabled_ui(!self.busy(), |ui| {
                    ui.menu_button("Open", |ui| {
                        self.footage_menu(ui, false);
                    });
                    ui.menu_button("Add", |ui| {
                        self.footage_menu(ui, true);
                    });
                    if subtle(ui, "Clear").clicked() && self.flush() {
                        self.clear_review();
                        self.refresh_catalog();
                        self.notice = Notice::new("Choose a video or folder to start", MUTED);
                    }
                });
            });
            section(ui, "Detection");
        }
        let busy = self.busy();
        let mut load_models = None;
        let backend = self.chosen_backend();
        ui.add_enabled_ui(!self.reviewing_locked(), |ui| {
            let prefs = &mut self.prefs.detection;
            if choice(ui, "Mode", &mut prefs.mode, Mode::ALL, Mode::label)
                && prefs.mode != Mode::Server
                && ai::loopback(&prefs.server).is_err()
            {
                // A partially typed or rejected server URL must not block
                // Quick scan or be persisted in an unrelated scan.
                prefs.server = Detection::default().server;
                prefs.server_model.clear();
                self.models.clear();
            }
            match prefs.mode {
                Mode::Signals => {
                    help(ui, "Find peaks in sound and motion. No AI model required.");
                }
                Mode::Director => {
                    choice(ui, "Vision model", &mut prefs.model, Vision::ALL, Vision::label);
                    if prefs.model == Vision::Qwen {
                        help(ui, "Recommended for reading on-screen events.");
                    }
                }
                Mode::Server => {
                    if single_line(ui, "Server on this PC", &mut prefs.server, "http://127.0.0.1:1234", 100).changed() {
                        self.models.clear();
                        prefs.server_model.clear();
                    }
                    single_line(ui, "Vision model ID", &mut prefs.server_model, "Name from your server", 512);
                    ui.horizontal(|ui| {
                        if ui.add_enabled(!busy, Button::new("List models")).clicked() {
                            load_models = Some(prefs.server.clone());
                        }
                        if !self.models.is_empty() {
                            ui.menu_button("Choose", |ui| {
                                ui.set_max_width(320.);
                                for model in &self.models {
                                    if ui.add(Button::new(model).truncate()).on_hover_text(model).clicked() {
                                        prefs.server_model.clone_from(model);
                                        ui.close();
                                    }
                                }
                            });
                        }
                    });
                    ui.add(Label::new(small("Shares sampled frames and your focus text with this local server. It may forward them elsewhere.").color(CAUTION)).wrap());
                }
            }
            if prefs.mode == Mode::Director || prefs.ears {
                choice(ui, "AI processor", &mut prefs.compute, Compute::ALL, Compute::label);
                if prefs.compute == Compute::Auto {
                    help(ui, format!("Automatic selection: {}", backend.label()));
                }
                if backend == Compute::Vulkan {
                    help(ui, "Use Vulkan for AMD Radeon or another compatible GPU.");
                }
                if backend != Compute::Cpu {
                    let vision = if prefs.mode == Mode::Director { prefs.model } else { Vision::Lite };
                    let need = vision.memory_mib().max(if prefs.ears { Vision::Lite.memory_mib() } else { 0 }) + 1024;
                    help(ui, format!("Allow about {need} MiB of free GPU memory."));
                }
            }
            if prefs.mode != Mode::Signals || prefs.transcribe {
                single_line(ui, "Focus (optional)", &mut prefs.focus, "A play or a spoken phrase", 240);
            }
            if prefs.mode != Mode::Signals {
                ui.checkbox(&mut prefs.thorough, "Review the full timeline")
                    .on_hover_text("Sample six frames per window across the recording. Slower for long recordings.");
            }
            section(ui, "Highlight range");
            ranges(ui, prefs);
            if self.paths.is_empty() || self.paths.iter().any(|p| !clipper_core::media::supported(p)) {
                ui.checkbox(&mut prefs.recursive, "Include subfolders")
                    .on_hover_text("Applies to the next scan and any new watched folders.");
            }
            section(ui, "Audio");
            if ui.checkbox(&mut prefs.transcribe, "Transcribe speech")
                .on_hover_text("Use whisper.cpp on the CPU to find spoken moments and enable subtitle export.")
                .changed() && !prefs.transcribe && !prefs.valid_language() {
                prefs.language = Detection::default().language;
            }
            if prefs.transcribe {
                if choice(ui, "Speech model", &mut prefs.speech, Speech::ALL, Speech::label)
                    && prefs.speech == Speech::English
                {
                    prefs.language = "en".into();
                }
                if prefs.speech == Speech::Small {
                    single_line(ui, "Language code", &mut prefs.language, "en, fr, auto", 4);
                }
            }
            ui.checkbox(&mut prefs.ears, "Review reactions with LFM3")
                .on_hover_text("Listen to a short audio sample from each pick after detection. Requires the local LFM3-Omni model.");
            ui.collapsing("Advanced settings", |ui| {
                ui.horizontal(|ui| {
                    let caption = field(ui, "Audio track");
                    let mut track = prefs.track + 1;
                    if ui.add(DragValue::new(&mut track).range(1..=32)).labelled_by(caption.id).changed() {
                        prefs.track = track - 1;
                    }
                });
                help(ui, "Used for analysis and review. Choose which tracks to save in Export.");
                ui.checkbox(&mut prefs.low_power, "Limit CPU threads")
                    .on_hover_text("Limit supported analysis work to two threads.");
                ui.checkbox(&mut prefs.game_guard, "Game Guard");
                help(ui, "Wait to start queued scans during games. Pause AI review and unload managed models when a game starts.");
                if ui.button("Reset scan settings").clicked() {
                    *prefs = Detection::default();
                    self.models.clear();
                }
            });
            if let Err(e) = prefs.validate() {
                ui.colored_label(CAUTION, e.to_string());
            }
        });
        if let Some(address) = load_models {
            self.start("Reading local models", move |job| {
                ai::server_models(&address, &job.stop).map(Outcome::Models)
            });
        }
        let deps = self.display_packages();
        if !deps.is_empty() {
            let bytes = self.download_size(&deps);
            section(ui, "Local components");
            if bytes > 0 {
                help(
                    ui,
                    format!("{} to download before scanning.", assets::size(bytes)),
                );
            } else {
                help(ui, "Components found. Clipper verifies them before use.");
            }
            if ui
                .add_enabled(!busy, Button::new("Review setup and licenses"))
                .clicked()
            {
                self.dialog = Some(Dialog::Setup(deps));
            }
        }
    }

    fn footage_menu(&mut self, ui: &mut Ui, append: bool) {
        for (folder, title) in [(false, "Video files..."), (true, "Folder...")] {
            if ui.button(title).clicked() {
                ui.close();
                self.pick(folder, append);
            }
        }
    }

    fn chosen_backend(&self) -> Compute {
        assets::choose_backend(self.prefs.detection.compute, |kind| {
            self.components
                .iter()
                .any(|(p, s)| *p == Package::Runtime(kind) && s.installed)
        })
    }

    pub(super) fn display_packages(&self) -> Vec<Package> {
        let mut packages = assets::dependencies(&self.prefs.detection, self.chosen_backend());
        if self.tools.is_none() {
            packages.insert(0, Package::Ffmpeg);
        }
        packages
    }

    pub(super) fn download_size(&self, packages: &[Package]) -> u64 {
        self.components
            .iter()
            .filter(|(p, status)| packages.contains(p) && !status.installed)
            .map(|(_, s)| s.bytes)
            .sum()
    }

    fn scan_action(&mut self, ui: &mut Ui) {
        let packages = self.display_packages();
        let bytes = self.download_size(&packages);
        if bytes > 0 {
            let text = format!("Review setup  ·  {}", assets::size(bytes));
            if primary(ui, &text, ui.available_width(), !self.busy()).clicked() {
                self.dialog = Some(Dialog::Setup(packages));
            }
            return;
        }
        ui.horizontal(|ui| {
            let text = if self.scan.is_some() {
                "Scan again"
            } else {
                "Find highlights"
            };
            let width = ui.available_width() - 96.;
            if primary(ui, text, width, !self.busy())
                .on_hover_text("Start a new scan (Ctrl+Enter)")
                .clicked()
            {
                self.run_scan(false);
            }
            let available = self.scheduler.queue.is_some() && !self.reviewing_locked();
            if ui
                .add_enabled(available, Button::new("Queue").min_size(vec2(88., 36.)))
                .on_hover_text(
                    "Save a scan request with these settings. It runs when the queue is ready.",
                )
                .clicked()
            {
                self.run_scan(true);
            }
        });
    }

    fn clip_details(&mut self, ui: &mut Ui) {
        let Some(index) = self.selected else {
            help(ui, "Select a clip to see its details.");
            return;
        };
        let editable = !self.reviewing_locked();
        let clip = &mut self.scan.as_mut().unwrap().clips[index];
        ui.push_id(index, |ui| {
            ui.horizontal(|ui| {
                let status = if clip.original_range.is_some() {
                    "  ·  Trimmed"
                } else {
                    ""
                };
                ui.label(small(format!("Clip {:02}{status}", index + 1)));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    ui.label(mono(format!("{:.1} s", clip.duration())));
                });
            });
            ui.add(Label::new(RichText::new(&clip.reason).font(bold(19.))).wrap());
            ui.add(Label::new(small(&clip.engine)).truncate())
                .on_hover_text(&clip.engine);
        });
        let mut jump = None;
        ui.columns(3, |cols| {
            for (col, (name, t)) in cols.iter_mut().zip([
                ("Start", clip.start),
                ("Peak", clip.peak),
                ("End", clip.end),
            ]) {
                field(col, name);
                let time = timecode(t);
                let small_font = col.available_width() < 89. && time.len() > 8;
                let text = mono(time).size(if small_font { 10.5 } else { 12. });
                col.spacing_mut().button_padding.x = 2.;
                if col
                    .add_sized([col.available_width(), 30.], Button::new(text).truncate())
                    .on_hover_text(format!("Go to {}", name.to_lowercase()))
                    .clicked()
                {
                    jump = Some(t);
                }
            }
        });
        if !clip.evidence.is_empty() {
            section(
                ui,
                if clip.engine == "Quick scan" {
                    "Detection"
                } else {
                    "Evidence"
                },
            );
            ui.add(
                Label::new(RichText::new(&clip.evidence).size(13.).color(SECONDARY))
                    .wrap()
                    .selectable(true),
            );
        }
        let notes_label = section(ui, "Review notes");
        let changed = ui
            .push_id(("notes", index), |ui| {
                ui.add_enabled_ui(editable, |ui| {
                    let note = ui
                        .add(
                            TextEdit::multiline(&mut clip.note)
                                .hint_text("Add a note for this clip")
                                .desired_rows(3)
                                .desired_width(f32::INFINITY)
                                .margin(Margin::same(8))
                                .char_limit(5000),
                        )
                        .labelled_by(notes_label.id);
                    note.clone()
                        .on_hover_text("Clip notes are saved to the local library.");
                    let tags = single_line(ui, "Tags", &mut clip.tags, "Comma-separated tags", 500);
                    note.changed() || tags.changed()
                })
                .inner
            })
            .inner;
        if clip.visible_lines().next().is_some() {
            section(ui, "Transcript");
            for line in clip.visible_lines() {
                ui.horizontal_top(|ui| {
                    if subtle(ui, timecode(line.start))
                        .on_hover_text("Jump to this line")
                        .clicked()
                    {
                        jump = Some(line.start);
                    }
                    ui.add(
                        Label::new(RichText::new(&line.text).size(13.))
                            .wrap()
                            .selectable(true),
                    );
                });
            }
        }
        let mut reveal = None;
        if !clip.exports.is_empty() {
            section(ui, "Export history");
            for file in clip.exports.iter().rev() {
                if subtle(ui, label(file))
                    .on_hover_text(human_path(file))
                    .clicked()
                {
                    reveal = file.parent().map(Into::into);
                }
            }
        }
        if changed {
            self.mark_dirty();
        }
        if let Some(time) = jump {
            self.seek(time, false);
        }
        if let Some(path) = reveal {
            self.reveal(path);
        }
    }

    fn keep_action(&mut self, ui: &mut Ui) {
        let Some((i, keep)) = self.selected.zip(self.current().map(|clip| clip.keep)) else {
            help(ui, "Clear filters to see more clips.");
            return;
        };
        ui.horizontal(|ui| {
            let mut value = keep;
            let r = ui.add_enabled(
                !self.reviewing_locked(),
                egui::Checkbox::new(&mut value, "Keep clip"),
            );
            if r.on_hover_text("Toggle keep (K)").changed() {
                self.toggle_keep(i);
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                let scan = self.scan.as_ref().unwrap();
                ui.label(small(format!(
                    "{} of {} kept",
                    scan.kept(),
                    scan.clips.len()
                )));
            });
        });
    }

    fn range_editor(&mut self, ui: &mut Ui) {
        let draft = self.draft.as_mut().unwrap();
        let cursor = self.player.position;
        let duration = draft.video.media.duration;
        let previous = (draft.start, draft.end);
        ui.add(Label::new(strong(label(&draft.video.source))).truncate())
            .on_hover_text(human_path(&draft.video.source));
        help(
            ui,
            "Set start (I) and end (O) at the playhead, or type times in seconds.",
        );
        ui.horizontal(|ui| {
            field(ui, "Playhead");
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                ui.label(mono(format!(
                    "{} / {}",
                    timecode(cursor),
                    timecode(duration)
                )));
            });
        });
        let mut jump = None;
        for (title, t) in [("Start", &mut draft.start), ("End", &mut draft.end)] {
            ui.separator();
            ui.horizontal(|ui| {
                let caption = slot_label(ui, 44., 30., strong(title));
                ui.label(mono(timecode(*t)));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    ui.add(
                        DragValue::new(t)
                            .range(0. ..=duration)
                            .speed(0.1)
                            .fixed_decimals(2)
                            .suffix(" s"),
                    )
                    .labelled_by(caption.id);
                });
            });
            let (set, go) = pair(
                ui,
                &format!("Set {}", title.to_lowercase()),
                &format!("Go to {}", title.to_lowercase()),
            );
            if set {
                *t = cursor.clamp(0., duration);
            }
            if go {
                jump = Some(*t);
            }
        }
        ui.separator();
        let mut preview = false;
        ui.horizontal(|ui| {
            let playing = draft.preview.is_some();
            let title = if playing {
                "Full recording"
            } else {
                "Play range"
            };
            preview = ui
                .add_enabled(
                    self.tools.is_some() && (playing || draft.check().is_ok()),
                    Button::new(title),
                )
                .on_hover_text(if playing {
                    "Return to the full recording"
                } else {
                    "Preview just the proposed range before saving"
                })
                .clicked();
            if draft.editing.is_some()
                && subtle(ui, "Reset range")
                    .on_hover_text("Restore the start and end from before the first trim")
                    .clicked()
            {
                let original = draft.video.original();
                draft.start = original.start;
                draft.end = original.end;
                jump = Some(original.peak);
            }
        });
        if let Err(e) = draft.check() {
            ui.add(Label::new(small(e.to_string()).color(CAUTION)).wrap());
        } else {
            ui.label(strong(format!("{:.2} seconds", draft.end - draft.start)));
            if draft.editing.is_some() {
                let original = draft.video.original();
                if !draft.video.transcript.is_empty()
                    && (draft.start < original.start || draft.end > original.end)
                {
                    help(
                        ui,
                        "Added footage has no new transcript. Scan again to transcribe it.",
                    );
                } else {
                    help(ui, "Only the start and end times will change.");
                }
            } else {
                help(
                    ui,
                    "The new cut will be kept. Your recording stays unchanged.",
                );
            }
        }
        if previous != (draft.start, draft.end) && draft.preview.take().is_some() {
            jump.get_or_insert(cursor);
        }
        if preview {
            self.toggle_range_preview();
        } else if let Some(t) = jump {
            self.seek(t, false);
        }
    }

    fn export_settings(&mut self, ui: &mut Ui) {
        let Some(scan) = self.scan.as_ref() else {
            return;
        };
        let kept = scan.kept();
        ui.label(strong("Clips to export"));
        let selection = self.selected.map_or("Current clip".into(), |i| {
            format!("Current clip  ·  {:02}", i + 1)
        });
        ui.horizontal_wrapped(|ui| {
            ui.radio_value(&mut self.export_kept, true, format!("All kept  ({kept})"));
            ui.add_enabled_ui(self.selected.is_some(), |ui| {
                ui.radio_value(&mut self.export_kept, false, selection);
            });
        });
        if self.export_kept && self.visible.len() != scan.clips.len() {
            help(ui, "Includes kept clips hidden by your filters.");
        } else if !self.export_kept && self.current().is_some_and(|clip| !clip.keep) {
            help(ui, "This clip will export even though Keep is off.");
        }
        if !self.export_kept && self.selected.is_none() {
            ui.colored_label(CAUTION, "Select a clip or switch to All kept.");
        }
        section(ui, "Destination");
        let folder = &self.prefs.export.folder;
        let mut choose = false;
        if folder.as_os_str().is_empty() {
            choose = ui
                .add_sized([ui.available_width(), 32.], Button::new("Choose folder..."))
                .clicked();
        } else {
            ui.horizontal(|ui| {
                clipped(ui, label(folder), ui.available_width() - 88.)
                    .on_hover_text(human_path(folder));
                choose = subtle(ui, "Change").clicked();
            });
            ui.add(Label::new(small(human_path(folder))).truncate())
                .on_hover_text(human_path(folder));
        }
        let export = &mut self.prefs.export;
        if choice(ui, "Format", &mut export.format, Format::ALL, Format::label)
            && export.format == Format::Copy
        {
            export.subtitles = false;
        }
        let copy = export.format == Format::Copy;
        let description = export.format.description();
        if export.mute {
            help(ui, description.replace(" + AAC", ""));
        } else {
            help(ui, description);
        }
        audio_settings(ui, scan, self.selected, self.export_kept, export);
        if let Some((w, h)) = export.format.dimensions() {
            choice(
                ui,
                "Framing",
                &mut export.framing,
                Framing::ALL,
                Framing::label,
            );
            if export.framing == Framing::Action {
                help(
                    ui,
                    format!(
                        "Follow motion horizontally within the {w} × {h} crop. Manual cuts use the center."
                    ),
                );
            }
        }
        if !copy {
            choice(
                ui,
                "Encoder",
                &mut export.hardware,
                Hardware::ALL,
                Hardware::label,
            );
            if export.hardware != Hardware::Cpu {
                if let Some(hw) = &self.hardware {
                    let codec = export.codec();
                    let actual = hw.encoders.choose(codec, export.hardware);
                    help(
                        ui,
                        format!(
                            "Last check: {}. CPU fallback if encoding fails.",
                            codec.name(actual)
                        ),
                    );
                } else {
                    help(ui, "Falls back to CPU if the GPU fails.");
                }
            }
        }
        if copy {
            help(
                ui,
                "Choose a precise cut format for SRT subtitles or quality controls.",
            );
        } else {
            ui.checkbox(&mut export.subtitles, "Save .srt subtitles");
            if export.subtitles {
                ui.add(Label::new(small("Subtitles include the scan transcript, even if you leave out that audio.").color(CAUTION)).wrap());
            }
            ui.collapsing("Video quality", |ui| {
                let caption = field(ui, "Quality (lower is better)");
                ui.spacing_mut().slider_width = ui.available_width() - 75.;
                slider(ui, Slider::new(&mut export.quality, 12..=36)).labelled_by(caption.id);
            });
        }
        ui.collapsing("Filenames", |ui| {
            single_line(ui, "Template", &mut export.template, NAME_TEMPLATE, 256);
            help(ui, "{source}, {game}, {index}, {start}, {end}, {peak}, {duration}, {score}, {tag}, {date}, {preset}");
            if ui.button("Use default").clicked() {
                export.template = NAME_TEMPLATE.into();
            }
            let sample = if self.export_kept {
                scan.clips.iter().position(|c| c.keep)
            } else {
                self.selected
            };
            if let Some(index) = sample {
                match export::filename(&scan.clips[index], index + 1, export) {
                    Ok(name) => {
                        ui.add(Label::new(small(name)).wrap());
                    }
                    Err(e) => {
                        ui.colored_label(CAUTION, e.to_string());
                    }
                }
            }
        });
        if choose {
            self.output_folder();
        }
    }

    fn export_action(&mut self, ui: &mut Ui) {
        let Some(scan) = self.scan.as_ref() else {
            return;
        };
        let n = if self.export_kept {
            scan.kept()
        } else {
            usize::from(self.selected.is_some())
        };
        let label = if self.export_kept {
            format!("Export {n} kept")
        } else {
            "Export current clip".into()
        };
        let options = &self.prefs.export;
        let issue = scan.clips.iter().enumerate().find_map(|(i, clip)| {
            let included = if self.export_kept {
                clip.keep
            } else {
                Some(i) == self.selected
            };
            if included {
                options.check_audio(clip).err()
            } else {
                None
            }
        });
        let summary = if issue.is_some() {
            small("Missing audio track. Check Export audio.").color(CAUTION)
        } else {
            let subtitles = if options.subtitles { " + SRT" } else { "" };
            small(format!(
                "{}  ·  {}{subtitles}",
                options.format.label(),
                audio_label(options)
            ))
        };
        let caption = ui.add(Label::new(summary).truncate());
        if let Some(error) = &issue {
            caption.on_hover_text(error.to_string());
        }
        if primary(
            ui,
            &label,
            ui.available_width(),
            !self.busy() && n > 0 && issue.is_none(),
        )
        .clicked()
        {
            self.export(self.export_kept);
        }
    }
}

fn audio_label(export: &Export) -> String {
    if export.mute {
        "No audio".into()
    } else if let Some(n) = export.audio_track {
        format!("Track {n} only")
    } else {
        "All audio tracks".into()
    }
}

fn audio_settings(
    ui: &mut Ui,
    scan: &Scan,
    selected: Option<usize>,
    kept: bool,
    export: &mut Export,
) {
    let current = selected.and_then(|i| scan.clips.get(i));
    let mut available = 0;
    let mut unknown = false;
    for (i, clip) in scan.clips.iter().enumerate() {
        if (kept && clip.keep) || selected == Some(i) {
            available = available.max(clip.media.audio_tracks);
            unknown |= !clip.media.audio_tracks_known;
        }
    }
    let caption = field(ui, "Export audio");
    let mut choice = (export.mute, export.audio_track);
    egui::ComboBox::from_id_salt("export-audio")
        .selected_text(audio_label(export))
        .width(ui.available_width())
        .truncate()
        .show_ui(ui, |ui| {
            ui.selectable_value(&mut choice, (false, None), "All audio tracks");
            ui.selectable_value(&mut choice, (true, None), "No audio");
            let limit = if unknown { 32 } else { available.min(32) as u8 };
            for n in 1..=limit {
                ui.selectable_value(&mut choice, (false, Some(n)), format!("Track {n} only"));
            }
        })
        .response
        .labelled_by(caption.id);
    if choice != (export.mute, export.audio_track) {
        (export.mute, export.audio_track) = choice;
        // A transcript can carry speech from a track the user just excluded.
        export.subtitles = false;
    }
    if export.mute {
        return;
    }
    if unknown {
        help(
            ui,
            "Clipper checks imported recordings for the requested track at export.",
        );
    }
    if let Some(n) = export.audio_track {
        if current.is_some_and(|clip| export.check_audio(clip).is_err()) {
            ui.add(
                Label::new(
                    small(format!("This clip has no track {n}. Preview is silent.")).color(CAUTION),
                )
                .wrap(),
            );
        } else if scan.files > 1 {
            help(
                ui,
                "Check that this track has the same role in each recording.",
            );
        }
    } else if available > 1 || unknown {
        let preview = current.map_or(String::new(), |clip| {
            if !clip.media.can_select_audio(scan.settings.track) {
                return "Preview is silent. ".into();
            }
            let track = scan.settings.track + 1;
            if clip.media.audio_tracks_known {
                format!("Preview plays track {track}. ")
            } else {
                format!("Preview uses track {track} if available. ")
            }
        });
        ui.add(
            Label::new(
                small(format!("{preview}All tracks may include your mic or chat.")).color(CAUTION),
            )
            .wrap(),
        );
    } else if available == 0 {
        help(ui, "No audio in the selected recordings.");
    } else if current.is_some_and(|clip| !clip.media.can_select_audio(scan.settings.track)) {
        ui.add(
            Label::new(
                small("Preview is silent. Export includes all available audio.").color(CAUTION),
            )
            .wrap(),
        );
    }
}

fn ranges(ui: &mut Ui, settings: &mut Detection) {
    ui.columns(2, |cols| {
        for (col, (caption, seconds)) in cols.iter_mut().zip([
            ("Before", &mut settings.before),
            ("After", &mut settings.after),
        ]) {
            let label = field(col, caption);
            col.add_sized(
                [col.available_width(), 30.],
                DragValue::new(seconds)
                    .range(0. ..=90.)
                    .suffix(" s")
                    .speed(0.25)
                    .max_decimals(2),
            )
            .labelled_by(label.id);
        }
    });
    ui.horizontal(|ui| {
        let caption = field(ui, "Clips per recording");
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            ui.add(DragValue::new(&mut settings.limit).range(1..=200))
                .labelled_by(caption.id);
        });
    });
    let sensitivity = field(ui, "Sensitivity");
    ui.spacing_mut().slider_width = (ui.available_width() - 75.).max(80.);
    slider(ui, Slider::new(&mut settings.sensitivity, 0..=100))
        .labelled_by(sensitivity.id)
        .on_hover_text("A higher setting includes weaker moments.");
}
