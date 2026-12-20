//! Opt-in visual QA of the real renderer using a disposable profile. This
//! module and its command-line options are absent from normal releases.
use super::{Dialog, Inspector, Page, Workbench};
use anyhow::{Context as _, Result, ensure};
use clap::{Args, ValueEnum};
use clipper_core::{assets::Package, model::Mode, workflow::State};
use eframe::egui::{ColorImage, Context, Event, ViewportBuilder, ViewportCommand, vec2};
use std::{
    path::PathBuf,
    time::{Duration, Instant},
};

#[derive(Clone, Copy, Debug, ValueEnum, PartialEq, Eq)]
enum View {
    Review,
    Settings,
    Director,
    Setup,
    Server,
    StartScan,
    Results,
    Next,
    Play,
    Pause,
    Expand,
    Manual,
    AddCut,
    Trim,
    InvalidRange,
    IntroRange,
    Tighten,
    PreviewRange,
    SaveTrim,
    ToggleKeep,
    Locate,
    Relink,
    NoMatches,
    ClearSearch,
    Export,
    ExportCurrent,
    WriteKept,
    Library,
    Archived,
    Restore,
    Queue,
    QueueScan,
    Watch,
    WaitForGame,
    QueueResult,
    Hardware,
    TestHardware,
    Help,
    Details,
}

#[derive(Args)]
pub struct Options {
    /// Capture native PNGs here. Use a separate CLIPPER_NATIVE_HOME.
    #[arg(long)]
    capture_dir: Option<PathBuf>,
    #[arg(long, value_delimiter = ',', default_value = "review")]
    views: Vec<View>,
    #[arg(long, default_value_t = 1280)]
    width: u32,
    #[arg(long, default_value_t = 840)]
    height: u32,
    /// Pixels per point. Defaults to the current display scale.
    #[arg(long)]
    scale: Option<f32>,
    /// Explicit new path for the Locate/Relink QA sequence.
    #[arg(long)]
    replacement: Option<PathBuf>,
    /// Disposable input directory for a live watcher test.
    #[arg(long)]
    watch_folder: Option<PathBuf>,
}

impl Options {
    pub fn configure(&self, viewport: ViewportBuilder) -> Result<ViewportBuilder> {
        let Some(dir) = &self.capture_dir else {
            return Ok(viewport);
        };
        ensure!(
            std::env::var_os("CLIPPER_NATIVE_HOME").is_some(),
            "Set an isolated CLIPPER_NATIVE_HOME for captures"
        );
        ensure!(!self.views.is_empty(), "Choose at least one view");
        ensure!(
            (940..=3840).contains(&self.width) && (640..=2160).contains(&self.height),
            "Invalid capture size"
        );
        ensure!(
            self.scale.is_none_or(|s| (0.8..=2.).contains(&s)),
            "Choose a scale from 0.8 to 2"
        );
        std::fs::create_dir_all(dir)?;
        Ok(viewport
            .with_active(false)
            .with_inner_size([self.width as f32, self.height as f32]))
    }
}

pub struct Driver {
    opts: Options,
    index: usize,
    began: Instant,
    applied: bool,
    settled: u8,
    pending: bool,
    resized: bool,
}

impl Driver {
    pub fn new(opts: Options, ctx: &Context) -> Self {
        if opts.capture_dir.is_some()
            && let Some(scale) = opts.scale
        {
            ctx.set_pixels_per_point(scale);
        }
        Self {
            opts,
            index: 0,
            began: Instant::now(),
            applied: false,
            settled: 0,
            pending: false,
            resized: false,
        }
    }

    fn write(&self, image: &ColorImage, view: View, ctx: &Context) -> Result<()> {
        let dir = self.opts.capture_dir.as_ref().context("No capture path")?;
        let name = view.to_possible_value().unwrap().get_name().to_owned();
        let path = dir.join(format!("{:02}-{name}.png", self.index + 1));
        let (w, h) = (image.size[0] as u32, image.size[1] as u32);
        let bytes = image
            .pixels
            .iter()
            .flat_map(|p| p.to_array())
            .collect::<Vec<_>>();
        image::save_buffer(&path, &bytes, w, h, image::ColorType::Rgba8)?;
        println!(
            "Captured {name}: {w}x{h}, {:.2} px/pt",
            ctx.pixels_per_point()
        );
        Ok(())
    }
}

impl Workbench {
    pub(super) fn capture_frame(&mut self, ctx: &Context) {
        if self.capture.opts.capture_dir.is_none() {
            return;
        }
        if let Err(e) = self.drive_capture(ctx) {
            let path = self
                .capture
                .opts
                .capture_dir
                .as_ref()
                .unwrap()
                .join("capture-error.txt");
            let _ = std::fs::write(path, format!("{e:#}"));
            eprintln!("Capture failed: {e:#}");
            self.close_allowed = true;
            ctx.send_viewport_cmd(ViewportCommand::Close);
        }
    }

    fn drive_capture(&mut self, ctx: &Context) -> Result<()> {
        let Some(&view) = self.capture.opts.views.get(self.capture.index) else {
            self.close_allowed = true;
            ctx.send_viewport_cmd(ViewportCommand::Close);
            return Ok(());
        };
        ensure!(
            self.capture.began.elapsed().as_secs() < 300,
            "Timed out waiting for {view:?}"
        );
        ctx.request_repaint_after(Duration::from_millis(16));
        if !self.capture.resized {
            let opts = &self.capture.opts;
            if let Some(scale) = opts.scale {
                ctx.set_pixels_per_point(scale);
                ctx.send_viewport_cmd(ViewportCommand::InnerSize(vec2(
                    opts.width as f32,
                    opts.height as f32,
                )));
            }
            self.capture.resized = true;
            return Ok(());
        }
        if self.capture.pending {
            let image = ctx.input(|input| {
                input.events.iter().find_map(|e| match e {
                    Event::Screenshot { image, .. } => Some(image.clone()),
                    _ => None,
                })
            });
            if let Some(image) = image {
                self.capture.write(&image, view, ctx)?;
                let d = &mut self.capture;
                d.index += 1;
                d.applied = false;
                d.settled = 0;
                d.pending = false;
                d.began = Instant::now();
            }
            return Ok(());
        }
        if !self.capture.applied {
            if self.busy() || self.player.loading() {
                return Ok(());
            }
            self.drive_view(view)?;
            self.capture.applied = true;
            self.capture.began = Instant::now();
            return Ok(());
        }
        if view != View::StartScan && (self.busy() || self.player.loading()) {
            return Ok(());
        }
        if matches!(view, View::QueueResult | View::Watch | View::WaitForGame) {
            ensure!(
                self.scheduler.problem.is_empty(),
                "{}",
                self.scheduler.problem
            );
            let queue = self.scheduler.queue.as_ref().context("Queue unavailable")?;
            if view == View::Watch {
                let watch = queue.list.watches.last().context("No watched folder")?;
                ensure!(watch.issue.is_empty(), "{}", watch.issue);
                if watch.initializing() {
                    return Ok(());
                }
            } else if view == View::WaitForGame {
                if self.scheduler.game.is_none() {
                    return Ok(());
                }
            } else {
                let Some(entry) = queue.list.entries.last() else {
                    return Ok(());
                };
                match entry.state {
                    State::Waiting | State::Running => return Ok(()),
                    State::Finished => ensure!(
                        self.profile.load(&entry.scan_id).is_ok(),
                        "Missing queued scan"
                    ),
                    _ => anyhow::bail!("Queued scan did not finish: {}", entry.detail),
                }
            }
        }
        if matches!(view, View::Play | View::PreviewRange) {
            ensure!(self.player.error.is_empty(), "{}", self.player.error);
            if self.player.shown < 6 && self.player.playing() {
                return Ok(());
            }
            ensure!(self.player.shown > 1, "Preview did not play");
        }
        self.capture.settled = self.capture.settled.saturating_add(1);
        let settled =
            view == View::StartScan || self.capture.began.elapsed() >= Duration::from_millis(220);
        if self.capture.settled >= 5 && settled {
            ctx.send_viewport_cmd(ViewportCommand::Screenshot(Default::default()));
            self.capture.pending = true;
        }
        Ok(())
    }

    fn drive_view(&mut self, view: View) -> Result<()> {
        self.dialog = None;
        self.expanded = false;
        if self.draft.is_some()
            && !matches!(
                view,
                View::AddCut
                    | View::InvalidRange
                    | View::IntroRange
                    | View::Tighten
                    | View::PreviewRange
                    | View::SaveTrim
            )
        {
            self.cancel_manual();
        }
        let page = match view {
            View::Library | View::Archived | View::Restore => Page::Library,
            View::Queue | View::QueueScan | View::Watch | View::WaitForGame | View::QueueResult => {
                Page::Queue
            }
            View::Hardware | View::TestHardware => Page::Hardware,
            View::Help => Page::Help,
            _ => Page::Review,
        };
        if matches!(view, View::Library | View::Archived) {
            let archived = view == View::Archived;
            if self.show_archived != archived {
                self.show_archived = archived;
                if self.page == Page::Library {
                    self.refresh_catalog();
                }
            }
        }
        self.navigate(page);
        match view {
            View::Settings => self.inspector = Inspector::Scan,
            View::Setup if self.tools.is_none() => {
                self.dialog = Some(Dialog::Setup(vec![Package::Ffmpeg]));
            }
            View::Director | View::Setup | View::Server => {
                self.inspector = Inspector::Scan;
                self.prefs.detection.mode = if view == View::Server {
                    Mode::Server
                } else {
                    Mode::Director
                };
                if view == View::Setup {
                    self.dialog = Some(Dialog::Setup(self.required()));
                }
            }
            View::StartScan => self.run_scan(false),
            View::Results => ensure!(
                self.scan.is_some(),
                "Scan did not finish: {}",
                self.notice.title
            ),
            View::Next => self.step(1),
            View::Play => self.play_pause(),
            View::Pause => self.player.pause(),
            View::Expand => self.expanded = true,
            View::Manual => self.begin_manual(false),
            View::AddCut => self.save_manual(),
            View::Trim => {
                self.begin_trim();
                ensure!(self.draft.is_some(), "No clip to trim");
            }
            View::InvalidRange => {
                let draft = self.draft.as_ref().context("No active edit")?;
                self.seek(draft.video.peak.midpoint(draft.end), false);
                self.set_boundary(true);
                ensure!(
                    self.draft.as_ref().unwrap().check().is_err(),
                    "Expected to reject a missed peak"
                );
            }
            View::IntroRange => {
                let draft = self.draft.as_ref().context("No active edit")?;
                let first = draft
                    .video
                    .media
                    .video_start
                    .context("Unknown picture start")?;
                ensure!(first > 0.2, "Expected an audio intro");
                self.seek(first / 2., false);
                self.set_boundary(false);
                ensure!(
                    self.draft.as_ref().unwrap().check().is_err(),
                    "Expected to reject a range without a picture"
                );
            }
            View::Tighten => {
                let draft = self.draft.as_ref().context("No active edit")?;
                let start = draft.start.midpoint(draft.video.peak);
                let end = draft.end.midpoint(draft.video.peak);
                self.seek(start, false);
                self.set_boundary(true);
                self.seek(end, false);
                self.set_boundary(false);
                self.draft.as_ref().unwrap().check()?;
            }
            View::PreviewRange => {
                ensure!(self.draft.is_some(), "No range to preview");
                self.toggle_range_preview();
                ensure!(self.player.playing(), "No preview started");
            }
            View::SaveTrim => {
                let draft = self.draft.as_ref().context("No active edit")?;
                let i = draft.editing.context("Not trimming a saved clip")?;
                let bounds = (draft.start, draft.end);
                self.save_manual();
                ensure!(
                    self.draft.is_none() && self.save_error.is_empty(),
                    "Save failed"
                );
                let saved = self.profile.load(&self.scan.as_ref().unwrap().id)?;
                let clip = &saved.clips[i];
                ensure!((clip.start, clip.end) == bounds, "Trim did not persist");
            }
            View::ToggleKeep => self.toggle_keep(self.selected.context("No selected clip")?),
            View::Locate | View::Relink => {
                let index = self.selected.context("No selected clip")?;
                let old = self.current().context("No current clip")?.source.clone();
                let path = self
                    .capture
                    .opts
                    .replacement
                    .clone()
                    .context("Provide --replacement")?;
                if view == View::Locate {
                    ensure!(
                        !self.player.error.is_empty(),
                        "Expected a missing recording"
                    );
                    self.dialog = Some(Dialog::Relink(index, old, path));
                } else {
                    self.relink(index, path);
                }
            }
            View::NoMatches | View::ClearSearch => {
                self.search = if view == View::NoMatches {
                    "nonexistent phrase".into()
                } else {
                    String::new()
                };
                self.filter();
            }
            View::Export => self.inspector = Inspector::Export,
            View::ExportCurrent => {
                ensure!(self.current().is_some(), "Select a clip before exporting");
                self.export_kept = false;
                self.inspector = Inspector::Export;
            }
            View::WriteKept => {
                ensure!(
                    !self.prefs.export.folder.as_os_str().is_empty(),
                    "Configure a test export folder first"
                );
                self.export(true);
            }
            View::Restore => {
                ensure!(self.show_archived, "Show Archived before Restore");
                let item = self.archived.scans.first().context("No archived scan")?;
                self.restore(item.id.clone(), item.revision);
            }
            View::TestHardware => self.diagnostics(),
            View::QueueScan => self.run_scan(true),
            View::Watch => {
                let folder = self
                    .capture
                    .opts
                    .watch_folder
                    .clone()
                    .context("Provide --watch-folder")?;
                let settings = self.prefs.detection.clone();
                let exclude = self.prefs.export.folder.clone();
                self.update_queue(
                    |list| list.watch(folder, settings, exclude),
                    "Watching folder",
                );
            }
            View::Details => self.dialog = Some(Dialog::Details),
            View::Review
            | View::Library
            | View::Archived
            | View::Queue
            | View::Hardware
            | View::Help
            | View::WaitForGame
            | View::QueueResult => {}
        }
        Ok(())
    }
}
