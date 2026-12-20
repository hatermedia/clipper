use anyhow::{Context, Result, ensure};
use clipper_core::{
    ai::{self, Device},
    assets::{self, Package},
    export::Batch,
    hardware::Capabilities,
    job::{Job, Stop},
    media::{self, Tools},
    model::{Clip, Compute, Detection, Scan, label},
    scan,
    storage::{Catalog, ImportReport, Profile, Summary},
    workflow::{self, Queue, Snapshot, State},
};
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

pub struct Inputs {
    pub roots: Vec<PathBuf>,
    pub files: Vec<PathBuf>,
    pub first: Option<Clip>,
    pub problems: Vec<String>,
}

impl Inputs {
    pub fn inspect(
        tools: &Tools,
        roots: Vec<PathBuf>,
        settings: &Detection,
        exclude: PathBuf,
        job: &Job,
    ) -> Result<Self> {
        job.progress(0.05, "Finding recordings");
        let mut discovered = media::discover(&roots, settings.recursive, &exclude, &job.stop)?;
        if discovered.files.is_empty() {
            let message = discovered.errors.first().map_or(
                "No recordings found. Check the folder or include subfolders.",
                String::as_str,
            );
            anyhow::bail!("{message}");
        }
        let mut first = None;
        for file in discovered.files.iter().take(5) {
            job.check()?;
            job.progress(0.65, &format!("Reading {}", label(file)));
            match source(tools, file.clone(), job) {
                Ok(video) => {
                    first = Some(video);
                    break;
                }
                Err(e) => discovered.errors.push(format!("{}: {e:#}", label(file))),
            }
        }
        job.check()?;
        if first.is_none() && discovered.files.len() <= 5 {
            anyhow::bail!(
                "Could not read the selected video. Check that recording has finished.\n{}",
                discovered.errors.join("\n")
            );
        }
        Ok(Self {
            roots,
            files: discovered.files,
            first,
            problems: discovered.errors,
        })
    }
}

pub fn source(tools: &Tools, file: PathBuf, job: &Job) -> Result<Clip> {
    let info = tools.probe(&file, &job.stop)?;
    let duration = info.duration;
    let mut video = scan::manual(file, info, 0., duration)?;
    video.peak = (duration * 0.1)
        .min(2.)
        .max(video.media.video_start.unwrap_or_default());
    Ok(video)
}

// Inputs retain the chosen path, whereas discovery expands directory aliases
// (including Windows 8.3 names). The recording itself may already be gone.
fn same_recording(a: &Path, b: &Path) -> bool {
    if a == b {
        return true;
    }
    if a.file_name().is_none() || a.file_name() != b.file_name() {
        return false;
    }
    let directory = |p: &Path| {
        let parent = p.parent()?;
        let parent = if parent.as_os_str().is_empty() {
            Path::new(".")
        } else {
            parent
        };
        parent.canonicalize().ok()
    };
    matches!((directory(a), directory(b)), (Some(left), Some(right)) if left == right)
}

/// Save a copy so that a moved recording can be reviewed without rewriting
/// history. Matching metadata catches obvious mistakes but does not prove that
/// the bytes are identical; the user confirms the replacement in the dialog.
pub fn relink(
    profile: &Profile,
    tools: &Tools,
    mut scan: Box<Scan>,
    index: usize,
    replacement: PathBuf,
    job: &Job,
) -> Result<Outcome> {
    let previous = scan
        .clips
        .get(index)
        .context("Select a clip first")?
        .source
        .clone();
    let path = replacement
        .canonicalize()
        .context("Could not open the selected file")?;
    job.progress(0.1, "Checking the recording");
    let media = tools.probe(&path, &job.stop)?;
    for clip in scan
        .clips
        .iter_mut()
        .filter(|c| same_recording(&c.source, &previous))
    {
        job.check()?;
        let old = &clip.media;
        // Some 0.9 probes already swapped width and height for rotated files.
        let size_matches = (old.width == 0 || old.width == media.width)
            && (old.height == 0 || old.height == media.height);
        let imported_rotation = scan.imported && (old.width, old.height) == media.oriented_size();
        ensure!(
            (old.size_bytes == 0 || old.size_bytes == media.size_bytes)
                && (size_matches || imported_rotation)
                && (old.duration - media.duration).abs() <= 0.1
                && clip.end <= media.duration + 0.02,
            "The file does not match the recorded size, resolution or duration. Choose the original recording or scan the new file separately."
        );
        clip.source.clone_from(&path);
        clip.media.clone_from(&media);
    }
    let mut included = false;
    scan.inputs.retain_mut(|input| {
        if !same_recording(input, &previous) && !same_recording(input, &path) {
            return true;
        }
        if included {
            return false;
        }
        input.clone_from(&path);
        included = true;
        true
    });
    if !included {
        scan.inputs.push(path);
    }
    scan.id.clear();
    scan.created.clear();
    scan.revision = 0;
    job.progress(0.9, "Saving a separate review");
    job.check()?;
    profile.save(&mut scan)?;
    Ok(Outcome::Relinked(scan, index))
}

#[derive(Default)]
pub struct Hardware {
    pub encoders: Capabilities,
    pub devices: Vec<Device>,
    pub issues: Vec<String>,
    pub ffmpeg: PathBuf,
}

impl Hardware {
    pub fn inspect(profile: &Profile, tools: &Tools, job: &Job) -> Result<Self> {
        let mut result = Self {
            encoders: Capabilities::probe(tools, &job.part(0., 0.6))?,
            ffmpeg: tools.ffmpeg.clone(),
            ..Default::default()
        };
        for (i, kind) in [Compute::Vulkan, Compute::Cuda].into_iter().enumerate() {
            let package = Package::Runtime(kind);
            if !package.status(profile).installed {
                continue;
            }
            let part = job.part(0.6, 1.).item(i, 2);
            part.progress(0., &format!("Looking for {} devices", kind.label()));
            match package
                .verify(profile, &part)
                .and_then(|p| ai::devices(&p.join("llama-server.exe"), &part.stop))
            {
                Ok(devices) if devices.is_empty() => {
                    result
                        .issues
                        .push(format!("{} found no devices.", kind.label()));
                }
                Ok(devices) => result.devices.extend(devices),
                Err(error) => result.issues.push(format!("{}: {error:#}", kind.label())),
            }
            job.check()?;
        }
        Ok(result)
    }
}

pub enum Outcome {
    Inputs(Box<Inputs>),
    Source(Box<Clip>),
    Scan(Box<Scan>),
    Export(Box<Scan>, Batch),
    Setup(Vec<Package>),
    Checked(Hardware),
    Models(Vec<String>),
    History(Catalog),
    ArchiveList(Catalog),
    Archived(String),
    Restored(Summary),
    Opened(Box<Scan>),
    Relinked(Box<Scan>, usize),
    Imported(ImportReport),
}

pub fn setup(
    profile: &Profile,
    packages: &[Package],
    verify_only: bool,
    job: &Job,
) -> Result<Outcome> {
    ensure!(!packages.is_empty(), "Select components first");
    if verify_only {
        for (i, package) in packages.iter().enumerate() {
            package.verify(profile, &job.item(i, packages.len()))?;
        }
    } else {
        assets::setup(profile, packages, job)?;
    }
    Ok(Outcome::Setup(packages.to_vec()))
}

type Progress = Arc<Mutex<(f32, String)>>;

pub struct Running {
    pub title: String,
    pub queued: Option<u64>,
    pub started: Instant,
    pub stop: Stop,
    progress: Progress,
    worker: Option<JoinHandle<Result<Outcome>>>,
}

impl Running {
    pub fn launch(
        title: impl Into<String>,
        queued: Option<u64>,
        run: impl FnOnce(&Job) -> Result<Outcome> + Send + 'static,
    ) -> Self {
        let stop = Stop::default();
        let progress = Arc::new(Mutex::new((0., String::new())));
        let report = progress.clone();
        let job = Job::new(stop.clone(), move |p, text| {
            let mut value = report.lock().unwrap_or_else(|e| e.into_inner());
            *value = (p, text.into());
        });
        Self {
            title: title.into(),
            queued,
            started: Instant::now(),
            stop,
            progress,
            worker: Some(thread::spawn(move || run(&job))),
        }
    }

    pub fn progress(&self) -> (f32, String) {
        self.progress
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }

    pub fn take(&mut self) -> Option<Result<Outcome>> {
        if self.worker.as_ref()?.is_finished() {
            return Some(self.worker.take()?.join().unwrap_or_else(|_| {
                Err(anyhow::anyhow!(
                    "The worker stopped unexpectedly. Please retry."
                ))
            }));
        }
        None
    }
}

impl Drop for Running {
    fn drop(&mut self) {
        self.stop.cancel();
        if let Some(handle) = self.worker.take() {
            let _ = handle.join();
        }
    }
}

type Changes = Vec<(PathBuf, Result<Snapshot>)>;

pub struct Scheduler {
    pub queue: Option<Queue>,
    pub problem: String,
    pub game: Option<String>,
    pub exports: HashSet<PathBuf>,
    watcher: Option<JoinHandle<Changes>>,
    stop: Stop,
    next_poll: Instant,
    next_guard: Instant,
}

impl Drop for Scheduler {
    fn drop(&mut self) {
        self.stop.cancel();
        if let Some(handle) = self.watcher.take() {
            let _ = handle.join();
        }
    }
}

impl Scheduler {
    pub fn new(profile: &Profile) -> Self {
        let (queue, problem) = match Queue::open(profile) {
            Ok(queue) => (Some(queue), String::new()),
            Err(e) => (None, format!("{e:#}")),
        };
        Self {
            queue,
            problem,
            game: None,
            exports: HashSet::new(),
            watcher: None,
            stop: Stop::default(),
            next_poll: Instant::now(),
            next_guard: Instant::now(),
        }
    }

    pub fn count(&self) -> usize {
        self.queue.as_ref().map_or(0, |queue| {
            queue
                .list
                .entries
                .iter()
                .filter(|entry| matches!(entry.state, State::Waiting | State::Running))
                .count()
        })
    }

    pub fn enabled(&self) -> bool {
        self.problem.is_empty()
            && self.queue.as_ref().is_some_and(|queue| {
                !queue.list.paused && (self.count() > 0 || !queue.list.watches.is_empty())
            })
    }

    /// Existing recordings are baselined on a worker before automatic scans
    /// start. The settings for a watch are fixed until it is removed.
    pub fn check_folders(&mut self) -> Result<()> {
        let queue = self.queue.as_mut().context("Queue unavailable")?;
        let now = Instant::now();
        if self
            .watcher
            .as_ref()
            .is_some_and(|handle| handle.is_finished())
        {
            let result = self
                .watcher
                .take()
                .unwrap()
                .join()
                .map_err(|_| anyhow::anyhow!("Folder check stopped unexpectedly"))?;
            let mut list = queue.list.clone();
            let mut changed = false;
            for (folder, result) in result {
                let Some(watch) = list.watches.iter_mut().find(|w| w.same_folder(&folder)) else {
                    continue;
                };
                match result {
                    Ok(snapshot) => {
                        let (dirty, items) = watch.observe(snapshot, &self.exports);
                        changed |= dirty;
                        for item in items {
                            list.add(item)?;
                        }
                    }
                    Err(e) => {
                        let issue = format!("{e:#}");
                        changed |= watch.issue != issue;
                        watch.issue = issue;
                    }
                }
            }
            if changed {
                queue.update(|old| {
                    *old = list;
                    Ok(())
                })?;
            }
            self.next_poll = now + Duration::from_secs(5);
        }
        if self.watcher.is_none() && !queue.list.watches.is_empty() && now >= self.next_poll {
            let watches = queue.list.watches.clone();
            let stop = self.stop.clone();
            self.watcher = Some(thread::spawn(move || {
                watches
                    .into_iter()
                    .map(|w| {
                        let result = w.snapshot(&stop);
                        (w.folder, result)
                    })
                    .collect()
            }));
        }
        Ok(())
    }

    pub fn waiting_for_game(&mut self) -> bool {
        let guarded = self
            .queue
            .as_ref()
            .and_then(|q| q.list.entries.iter().find(|e| e.state == State::Waiting))
            .is_some_and(|item| item.request.settings.game_guard);
        if !guarded {
            self.game = None;
            self.next_guard = Instant::now();
            return false;
        }
        if Instant::now() >= self.next_guard {
            self.game = workflow::active_game();
            self.next_guard = Instant::now() + Duration::from_secs(3);
        }
        self.game.is_some()
    }
}
