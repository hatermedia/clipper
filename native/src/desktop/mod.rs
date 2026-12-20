//! Native workbench. The CLI and this UI share all media, model, library and
//! output code. Only the UI thread changes the active review.
mod actions;
#[cfg(feature = "capture")]
pub mod capture;
mod inspector;
mod pages;
mod player;
mod review;
mod shell;
#[cfg(test)]
mod tests;
pub mod theme;
mod work;

use crate::Args;
use anyhow::{Context as _, Result, ensure};
use clipper_core::{
    assets::{self, Package},
    job::Job,
    media::Tools,
    model::{Clip, Mode, Scan, label},
    storage::{Catalog, Preferences, Profile},
    workflow::{Request, State},
};
use eframe::egui::{self, Color32, Context, TextureHandle};
use player::Player;
use std::{
    path::PathBuf,
    time::{Duration, Instant},
};
use theme::{CAUTION, ERROR, MUTED, OK};
use work::{Outcome, Running, Scheduler};

#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
enum Page {
    #[default]
    Review,
    Library,
    Queue,
    Hardware,
    Help,
}

#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
enum Inspector {
    #[default]
    Scan,
    Details,
    Export,
}

enum Dialog {
    Details,
    Setup(Vec<Package>),
    Archive(String, u64, String),
    Relink(usize, PathBuf, PathBuf),
    Close,
    Discard,
}

struct Notice {
    title: String,
    color: Color32,
    details: Vec<String>,
    folder: Option<PathBuf>,
}

impl Notice {
    fn new(title: impl Into<String>, color: Color32) -> Self {
        Self {
            title: title.into(),
            color,
            details: Vec::new(),
            folder: None,
        }
    }
}

struct Draft {
    video: Clip,
    start: f64,
    end: f64,
    editing: Option<usize>,
    preview: Option<Clip>,
}

impl Draft {
    fn check(&self) -> Result<()> {
        self.video.check_range(self.start, self.end)
    }
}

pub struct Workbench {
    ctx: Context,
    mark: TextureHandle,
    profile: Profile,
    prefs: Preferences,
    preferences_error: String,
    tools: Option<Tools>,
    tools_error: String,
    page: Page,
    inspector: Inspector,
    export_kept: bool,
    preview_framing: bool,
    dialog: Option<Dialog>,
    notice: Notice,
    catalog: Catalog,
    archived: Catalog,
    show_archived: bool,
    library_query: String,
    paths: Vec<PathBuf>,
    files: Vec<PathBuf>,
    source: Option<Clip>,
    scan: Option<Scan>,
    selected: Option<usize>,
    visible: Vec<usize>,
    search: String,
    kept_only: bool,
    top_scores: bool,
    scroll_to_selection: bool,
    focus_search: bool,
    draft: Option<Draft>,
    player: Player,
    from_poster: bool,
    scrubbing: Option<(f64, bool)>,
    expanded: bool,
    task: Option<Running>,
    scheduler: Scheduler,
    models: Vec<String>,
    components: Vec<(Package, assets::Status)>,
    hardware: Option<work::Hardware>,
    dirty_since: Option<Instant>,
    save_error: String,
    close_allowed: bool,
    smoke_frames: Option<u8>,
    #[cfg(feature = "capture")]
    capture: capture::Driver,
}

impl Workbench {
    pub fn new(ctx: &Context, profile: Profile, args: Args) -> Self {
        let mark = theme::install(ctx);
        let (prefs, preferences_error) = match profile.preferences() {
            Ok(prefs) => (prefs, String::new()),
            Err(e) => (Preferences::default(), format!("{e:#}")),
        };
        let scheduler = Scheduler::new(&profile);
        let mut app = Self {
            ctx: ctx.clone(),
            mark,
            profile,
            prefs,
            preferences_error,
            tools: None,
            tools_error: String::new(),
            page: Page::Review,
            inspector: Inspector::Scan,
            export_kept: true,
            preview_framing: true,
            dialog: None,
            notice: Notice::new("Choose a video or folder to start", MUTED),
            catalog: Default::default(),
            archived: Default::default(),
            show_archived: false,
            library_query: String::new(),
            paths: vec![],
            files: vec![],
            source: None,
            scan: None,
            selected: None,
            visible: vec![],
            search: String::new(),
            kept_only: false,
            top_scores: false,
            scroll_to_selection: false,
            focus_search: false,
            draft: None,
            player: Player::default(),
            from_poster: false,
            scrubbing: None,
            expanded: false,
            task: None,
            scheduler,
            models: vec![],
            components: Vec::new(),
            hardware: None,
            dirty_since: None,
            save_error: String::new(),
            close_allowed: false,
            smoke_frames: args.smoke_test.then_some(4),
            #[cfg(feature = "capture")]
            capture: capture::Driver::new(args.capture, ctx),
        };
        app.find_tools();
        if !app.preferences_error.is_empty() {
            app.notice = Notice::new(
                "Settings could not be loaded. Using temporary defaults.",
                CAUTION,
            );
            app.notice.details.push(app.preferences_error.clone());
        }
        if let Some(id) = args.scan_id {
            app.open_scan(&id);
        } else if !args.inputs.is_empty() {
            app.choose_inputs(args.inputs);
        } else if !args.smoke_test {
            app.refresh_catalog();
        }
        app
    }

    fn find_tools(&mut self) {
        self.components = assets::packages()
            .map(|p| (p, p.status(&self.profile)))
            .collect();
        match Tools::locate() {
            Ok(tools) => {
                self.tools = Some(tools);
                self.tools_error.clear();
            }
            Err(e) => {
                self.tools = None;
                self.tools_error = format!("{e:#}");
                self.notice = Notice::new("Set up FFmpeg to preview, scan and export.", CAUTION);
                self.notice.details.push(self.tools_error.clone());
            }
        }
    }

    fn current(&self) -> Option<&Clip> {
        self.scan.as_ref()?.clips.get(self.selected?)
    }

    fn video(&self) -> Option<&Clip> {
        self.draft
            .as_ref()
            .map(|d| d.preview.as_ref().unwrap_or(&d.video))
            .or_else(|| self.current())
            .or_else(|| {
                if self.scan.as_ref().is_none_or(|s| s.clips.is_empty()) {
                    self.source.as_ref()
                } else {
                    None
                }
            })
    }

    fn request(&self) -> Request {
        Request {
            inputs: self.paths.clone(),
            settings: self.prefs.detection.clone(),
            exclude: self.prefs.export.folder.clone(),
        }
    }

    fn busy(&self) -> bool {
        self.task.is_some()
    }

    fn reviewing_locked(&self) -> bool {
        self.task.as_ref().is_some_and(|run| run.queued.is_none())
    }

    fn report_error(&mut self, title: &str, error: impl std::fmt::Display) {
        let text = display_paths(&error.to_string());
        let first = text.lines().next().unwrap_or("See details");
        let summary = if first.contains("ffprobe") || first.contains("moov atom not found") {
            "Could not read the video. Check that recording has finished."
        } else if first.chars().count() > 120 {
            "Task failed. See Details for the full message."
        } else {
            first
        };
        self.notice = Notice::new(format!("{title}: {summary}"), ERROR);
        self.notice.details.push(text);
    }

    fn start(
        &mut self,
        title: impl Into<String>,
        task: impl FnOnce(&Job) -> Result<Outcome> + Send + 'static,
    ) {
        if !self.busy() {
            self.task = Some(Running::launch(title, None, task));
            self.ctx.request_repaint();
        }
    }

    fn advance(&mut self) {
        if let Some(task) = self.task.as_mut() {
            self.ctx.request_repaint_after(Duration::from_millis(50));
            if let Some(result) = task.take() {
                let task = self.task.take().unwrap();
                let queued = task.queued;
                let stopped = task.stop.cancelled();
                let title = task.title.clone();
                drop(task);
                self.complete(&title, queued, stopped, result);
            }
        }
        if self
            .dirty_since
            .is_some_and(|t| t.elapsed() >= Duration::from_millis(550))
            && self.save_error.is_empty()
        {
            self.flush();
        }
        if self.player.update(&self.ctx, self.prefs.volume) {
            self.from_poster = true;
            if self.prefs.loop_playback && self.page == Page::Review {
                self.play_pause();
            }
        }
        if self.scheduler.enabled() && self.smoke_frames.is_none() {
            self.ctx.request_repaint_after(Duration::from_millis(750));
            if let Err(e) = self.schedule() {
                self.scheduler.problem = format!("{e:#}");
                self.report_error("Queue stopped", format!("{e:#}"));
            }
        }
    }

    fn schedule(&mut self) -> Result<()> {
        self.scheduler.check_folders()?;
        if self.busy() || self.dialog.is_some() || self.scheduler.waiting_for_game() {
            return Ok(());
        }
        let Some(tools) = self.tools.clone() else {
            return Ok(());
        };
        let Some(queue) = &mut self.scheduler.queue else {
            return Ok(());
        };
        if let Some((id, request)) = queue.take_next()? {
            let profile = self.profile.clone();
            let name = format!("Queue: {}", request.name());
            self.task = Some(Running::launch(name, Some(id), move |job| {
                request
                    .run(&profile, &tools, job)
                    .map(Box::new)
                    .map(Outcome::Scan)
            }));
            self.ctx.request_repaint();
        }
        Ok(())
    }

    fn finish_queued(&mut self, id: u64, stopped: bool, result: &Result<Outcome>) -> Result<()> {
        let queue = self.scheduler.queue.as_mut().context("Queue closed")?;
        queue.update(|list| {
            let entry = list.entry(id)?;
            match result {
                Ok(Outcome::Scan(scan)) => {
                    entry.scan_id = scan.id.clone();
                    entry.state = State::Finished;
                    entry.detail = format!(
                        "{} clips, {} file errors",
                        scan.clips.len(),
                        scan.errors.len()
                    );
                }
                _ if stopped => {
                    entry.state = State::Stopped;
                    entry.detail = "Cancelled".into();
                }
                Err(e) => {
                    entry.state = State::Failed;
                    entry.detail = format!("{e:#}");
                }
                _ => anyhow::bail!("Unexpected queue result"),
            }
            Ok(())
        })
    }

    fn complete(
        &mut self,
        title: &str,
        queued: Option<u64>,
        stopped: bool,
        result: Result<Outcome>,
    ) {
        if let Some(id) = queued
            && let Err(e) = self.finish_queued(id, stopped, &result)
        {
            self.scheduler.problem = format!("{e:#}");
        }
        let outcome = match result {
            Ok(outcome) => outcome,
            Err(_) if stopped => {
                self.notice = Notice::new(format!("{title} cancelled"), CAUTION);
                return;
            }
            Err(e) => {
                self.report_error(title, format!("{e:#}"));
                return;
            }
        };
        match outcome {
            Outcome::Inputs(inputs) => {
                self.clear_review();
                self.paths = inputs.roots;
                self.files = inputs.files;
                self.source = inputs.first;
                self.show_poster();
                let mut title = format!("{} selected", count(self.files.len(), "recording"));
                if !inputs.problems.is_empty() {
                    title += &format!(" · {}", count(inputs.problems.len(), "issue"));
                }
                self.notice = Notice::new(
                    title,
                    if inputs.problems.is_empty() {
                        MUTED
                    } else {
                        CAUTION
                    },
                );
                self.notice.details = inputs.problems;
            }
            Outcome::Source(clip) => {
                self.source = Some(*clip);
                self.begin_manual(true);
            }
            Outcome::Scan(scan) if queued.is_some() => {
                self.notice = report_scan(&scan, &format!("Queued scan saved: {}", scan.title()));
                self.remember(&scan);
            }
            Outcome::Scan(scan) => {
                self.notice = report_scan(&scan, "Scan saved");
                self.adopt(*scan, false);
            }
            Outcome::Opened(scan) => {
                self.notice = report_scan(&scan, "Opened from Library");
                self.adopt(*scan, true);
            }
            Outcome::Relinked(scan, index) => {
                self.adopt(*scan, true);
                if self.selected != Some(index) {
                    self.select(index, true);
                }
                self.notice = Notice::new(
                    "Recording located. Saved a new scan and kept the original.",
                    OK,
                );
            }
            Outcome::History(catalog) => self.catalog = catalog,
            Outcome::ArchiveList(catalog) => self.archived = catalog,
            Outcome::Archived(id) => {
                if self.scan.as_ref().is_some_and(|s| s.id == id) {
                    self.clear_review();
                }
                self.catalog.scans.retain(|s| s.id != id);
                self.notice = Notice::new(
                    "Scan archived. Choose Archived in Library to restore it.",
                    OK,
                );
            }
            Outcome::Restored(summary) => {
                self.archived
                    .scans
                    .retain(|s| s.id != summary.id || s.revision != summary.revision);
                self.catalog.scans.retain(|s| s.id != summary.id);
                self.catalog.scans.insert(0, summary);
                self.notice = Notice::new("Scan restored to Library.", OK);
            }
            Outcome::Imported(report) => {
                self.notice = Notice::new(
                    format!(
                        "{} imported, {} already in Library or Archived",
                        count(report.imported, "scan"),
                        report.skipped
                    ),
                    if report.errors.is_empty() {
                        OK
                    } else {
                        CAUTION
                    },
                );
                self.notice.details = report.errors;
                self.refresh_catalog();
            }
            Outcome::Setup(packages) => {
                self.hardware = None;
                self.find_tools();
                self.notice = Notice::new(
                    format!("{} verified", count(packages.len(), "component")),
                    OK,
                );
                self.notice.details = packages
                    .iter()
                    .map(|p| p.status(&self.profile).name)
                    .collect();
                if !self.paths.is_empty() && self.source.is_none() && self.scan.is_none() {
                    self.choose_inputs(self.paths.clone());
                } else if self.current().is_some() && self.player.texture.is_none() {
                    self.show_poster();
                }
            }
            Outcome::Checked(details) => {
                self.hardware = Some(details);
                self.notice = Notice::new("Hardware check complete. See Hardware for results.", OK);
            }
            Outcome::Models(models) => {
                if !models.contains(&self.prefs.detection.server_model) {
                    self.prefs.detection.server_model.clone_from(&models[0]);
                }
                self.notice = Notice::new(
                    format!("{} available on this PC", count(models.len(), "model")),
                    OK,
                );
                self.models = models;
            }
            Outcome::Export(scan, report) => {
                let mut encoders = Vec::new();
                for item in &report.outputs {
                    if !encoders.contains(&item.encoder) {
                        encoders.push(item.encoder.clone());
                    }
                    if let Ok(path) = item.path.canonicalize() {
                        self.scheduler.exports.insert(path);
                    }
                }
                let mut text = format!("{} exported", count(report.outputs.len(), "clip"));
                if !encoders.is_empty() {
                    text += &format!(" using {}", encoders.join(", "));
                }
                if !report.errors.is_empty() {
                    text += &format!(" · {} failed", report.errors.len());
                }
                if report.cancelled {
                    text += " · cancelled";
                } else if !report.warnings.is_empty() && report.errors.is_empty() {
                    text += " · see warnings";
                }
                let level = if !report.errors.is_empty() {
                    ERROR
                } else if !report.warnings.is_empty() || report.cancelled {
                    CAUTION
                } else {
                    OK
                };
                self.notice = Notice::new(text, level);
                self.notice.folder = report
                    .outputs
                    .first()
                    .and_then(|o| o.path.parent())
                    .map(PathBuf::from);
                self.notice.details.extend(report.errors);
                self.notice.details.extend(report.warnings);
                for output in report.outputs {
                    self.notice.details.push(format!(
                        "{} · {:.2} s · {}",
                        output.encoder,
                        output.duration,
                        human_path(&output.path)
                    ));
                    if let Some(srt) = output.subtitles {
                        self.notice
                            .details
                            .push(format!("Subtitles · {}", human_path(&srt)));
                    }
                }
                if let Some(error) = report.history_error {
                    self.mark_dirty();
                    self.save_error = format!("Export history: {error}");
                } else {
                    self.remember(&scan);
                }
                self.scan = Some(*scan);
            }
        }
    }

    fn required(&self) -> Vec<Package> {
        let mut packages = assets::required(&self.profile, &self.prefs.detection);
        if self.tools.is_none() {
            packages.insert(0, Package::Ffmpeg);
        }
        packages
    }

    fn validate_request(&self) -> Result<()> {
        ensure!(!self.paths.is_empty(), "Open a recording or folder first");
        let settings = &self.prefs.detection;
        settings.validate()?;
        if settings.mode == Mode::Server {
            ensure!(
                !settings.server_model.trim().is_empty(),
                "Enter or select a vision model"
            );
        }
        Ok(())
    }
}

fn count(n: usize, thing: &str) -> String {
    format!("{n} {thing}{}", if n == 1 { "" } else { "s" })
}

fn report_scan(scan: &Scan, prefix: &str) -> Notice {
    let issues = scan.errors.len() + scan.warnings.len();
    let mut message = format!(
        "{prefix} · {} in {} · {}",
        count(scan.clips.len(), "clip"),
        count(scan.files, "recording"),
        scan.backend
    );
    if issues > 0 {
        message += &format!(" · {}", count(issues, "issue"));
    }
    let mut status = Notice::new(message, if issues > 0 { CAUTION } else { OK });
    status.details.extend(scan.errors.clone());
    status.details.extend(scan.warnings.clone());
    status
}

fn human_path(path: &std::path::Path) -> String {
    let text = display_paths(&path.to_string_lossy());
    if cfg!(windows) {
        text.replace('/', "\\")
    } else {
        text
    }
}

fn display_paths(message: &str) -> String {
    if cfg!(windows) {
        message.replace(r"\\?\UNC\", r"\\").replace(r"\\?\", "")
    } else {
        message.into()
    }
}

fn clip_title(clip: &Clip) -> String {
    format!("{} · {}", label(&clip.source), clip.reason)
}

impl eframe::App for Workbench {
    fn update(&mut self, ctx: &Context, _frame: &mut eframe::Frame) {
        self.advance();
        self.draw(ctx);
        if let Some(frames) = self.smoke_frames.as_mut() {
            *frames = frames.saturating_sub(1);
            if *frames == 0 {
                self.close_allowed = true;
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            }
            ctx.request_repaint();
        }
        #[cfg(feature = "capture")]
        self.capture_frame(ctx);
    }

    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        self.player.pause();
        self.task.take();
        self.flush();
        if self.preferences_error.is_empty() && self.smoke_frames.is_none() {
            let _ = self.profile.save_preferences(&self.prefs);
        }
    }
}
