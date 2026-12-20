//! File discovery, measurements and review. Network downloads are a separate
//! explicit action. A failed AI review never becomes a fabricated Quick scan.
use crate::{
    ai::Service,
    assets::{self, Package},
    game_guard::Guard,
    job::Job,
    media::{self, Tools},
    model::{Clip, Compute, Detection, Media, Mode, Scan, Vision, clock, label, now},
    review::{self, Candidate},
    signals::Track,
    speech,
    storage::Profile,
};
use anyhow::{Context, Result, bail, ensure};
use std::path::{Path, PathBuf};

struct Director<'a> {
    profile: &'a Profile,
    settings: &'a Detection,
    guard: Guard<Service>,
    warnings: Vec<String>,
    backend: String,
}

impl<'a> Director<'a> {
    fn new(profile: &'a Profile, settings: &'a Detection) -> Self {
        Self {
            profile,
            settings,
            guard: Guard::new(
                settings.game_guard && (settings.mode != Mode::Signals || settings.ears),
            ),
            warnings: Vec::new(),
            backend: String::new(),
        }
    }

    fn start(
        profile: &Profile,
        settings: &Detection,
        warnings: &mut Vec<String>,
        vision: Vision,
        job: &Job,
    ) -> Result<Service> {
        let mut launch = assets::launch(profile, settings, vision, &job.part(0., 0.55))?;
        job.progress(
            0.55,
            &format!("Loading {} on {}", vision.label(), launch.compute.label()),
        );
        let result = Service::launch(&launch, &job.stop);
        let error = match result {
            Ok(service) => return Ok(service),
            Err(e) if launch.compute == Compute::Cpu => return Err(e),
            Err(e) => e,
        };
        job.check()?;
        warnings.push(format!(
            "{} could not load {}: {error:#}",
            launch.compute.label(),
            vision.label()
        ));
        if settings.compute == Compute::Auto
            && launch.compute != Compute::Vulkan
            && Package::Runtime(Compute::Vulkan).status(profile).installed
        {
            let other = Detection {
                compute: Compute::Vulkan,
                ..settings.clone()
            };
            job.progress(0.67, "Trying the installed Vulkan runtime");
            if let Ok(vulkan) = assets::launch(profile, &other, vision, &job.part(0.67, 0.8))
                && let Ok(service) = Service::launch(&vulkan, &job.stop)
            {
                return Ok(service);
            }
        }
        job.check()?;
        job.progress(0.8, "GPU unavailable. Loading on CPU");
        if Package::Runtime(Compute::Cpu).status(profile).installed {
            launch.exe = Package::Runtime(Compute::Cpu)
                .verify(profile, &job.part(0.8, 0.9))?
                .join("llama-server.exe");
        }
        launch.compute = Compute::Cpu;
        let service = Service::launch(&launch, &job.stop)
            .with_context(|| format!("CPU fallback also failed. First error: {error:#}"))?;
        warnings.push(
            "AI ran on CPU. Close GPU-heavy programs or check the GPU driver for faster scans."
                .into(),
        );
        Ok(service)
    }

    fn call<R>(
        &mut self,
        ears: bool,
        job: &Job,
        work: impl Fn(&Service, &Job) -> Result<R>,
    ) -> Result<R> {
        let settings = self.settings;
        self.guard.run(job, |slot, part| {
            if slot.is_none() {
                let service = if !ears && settings.mode == Mode::Server {
                    Service::connect(&settings.server, &settings.server_model)?
                } else {
                    let model = if ears { Vision::Lite } else { settings.model };
                    let mut warnings = Vec::new();
                    let service = Self::start(self.profile, settings, &mut warnings, model, part)?;
                    self.warnings.extend(warnings);
                    service
                };
                if !ears {
                    self.backend.clone_from(&service.backend);
                }
                *slot = Some(service);
            }
            work(slot.as_ref().context("AI was stopped")?, part)
        })
    }

    fn review(
        &mut self,
        tools: &Tools,
        source: &Path,
        media: &Media,
        track: &Track,
        job: &Job,
    ) -> Result<Vec<Candidate>> {
        let settings = self.settings;
        let windows = windows(track, settings, media.first_picture());
        ensure!(!windows.is_empty(), "No picture during this recording");
        let startup = if self.guard.loaded() { 0. } else { 0.14 };
        self.call(false, &job.part(0., startup), |_, _| Ok(()))?;
        let mut candidates = Vec::new();
        let mut errors = Vec::new();
        let mut consecutive = 0;
        let engine = if settings.mode == Mode::Server {
            settings.server_model.as_str()
        } else {
            settings.model.label()
        };
        for (i, &(start, end)) in windows.iter().enumerate() {
            let part = job.part(startup, 1.).item(i, windows.len());
            let title = format!(
                "Reviewing {} at {} ({}/{})",
                label(source),
                clock(start),
                i + 1,
                windows.len()
            );
            let result = self.call(false, &part, |service, request| {
                request.progress(0.12, &title);
                let jpeg = tools.sheet(source, media, start, end, &request.stop)?;
                service.review(&jpeg, &settings.focus, &request.stop)
            });
            job.check()?;
            match result {
                Ok(reading) => {
                    consecutive = 0;
                    if let Some(event) =
                        review::visual(reading, (start, end), track, settings, engine)
                    {
                        candidates.push(event);
                    }
                }
                Err(e) => {
                    errors.push(format!("{}: {e:#}", clock(start)));
                    consecutive += 1;
                    if consecutive >= 3 {
                        self.guard.release();
                        bail!(
                            "Local AI could not review three consecutive windows. {}",
                            errors.last().unwrap()
                        );
                    }
                }
            }
            part.progress(1., &title);
        }
        if let Some(first) = errors.first() {
            ensure!(
                errors.len() < windows.len(),
                "No AI review succeeded. {first}"
            );
            self.warnings.push(format!(
                "{}: skipped {} AI windows. {first}",
                label(source),
                errors.len()
            ));
        }
        Ok(candidates)
    }

    fn reactions(&mut self, tools: &Tools, clips: &mut [Clip], job: &Job) -> Result<()> {
        if !self.settings.ears || !clips.iter().any(|c| c.media.audio_tracks > 0) {
            return Ok(());
        }
        // Never load two large models in parallel. In particular the vision
        // runtime must release its GPU allocations before the LFM3 ears pass.
        if self.settings.mode != Mode::Director || self.settings.model != Vision::Lite {
            self.guard.release();
        }
        self.call(true, &job.part(0., 0.12), |_, _| Ok(()))?;
        let count = clips.len();
        for (i, clip) in clips.iter_mut().enumerate() {
            job.check()?;
            if clip.media.audio_tracks == 0 {
                continue;
            }
            media::check_source(&clip.source, &clip.media)?;
            let part = job.part(0.12, 1.).item(i, count);
            let track = self.settings.track;
            let reaction = self.call(true, &part, |service, request| {
                request.progress(0.15, &format!("Checking reactions ({}/{count})", i + 1));
                let wav = speech::reaction_sample(tools, clip, track, request)?;
                service.listen(&wav, &request.stop)
            })?;
            review::corroborate(clip, reaction);
        }
        Ok(())
    }

    fn file(&mut self, tools: &Tools, source: &Path, job: &Job) -> Result<Vec<Clip>> {
        let settings = self.settings;
        job.progress(0., &format!("Opening {}", label(source)));
        let info = tools.probe(source, &job.stop)?;
        let ai = settings.mode != Mode::Signals;
        let asr = settings.transcribe && info.audio_tracks > 0;
        let measured = match (ai, asr) {
            (true, true) => 0.22,
            (true, false) => 0.32,
            (false, true) => 0.48,
            (false, false) => 0.97,
        };
        let track = Track::analyze(tools, source, &info, settings, &job.part(0.02, measured))?;
        let spoken = if asr {
            if ai { 0.47 } else { 0.98 }
        } else {
            measured
        };
        if info.audio_tracks == 0 && (settings.transcribe || settings.ears) {
            self.warnings.push(format!(
                "{} has no audio. Skipped speech and reactions.",
                label(source)
            ));
        }
        let lines = speech::transcribe(
            tools,
            self.profile,
            source,
            &info,
            settings,
            &job.part(measured, spoken),
        )?;
        let mut candidates = if ai {
            self.review(tools, source, &info, &track, &job.part(spoken, 0.99))?
        } else {
            review::quick(&track, settings)
        };
        candidates.extend(review::social(&lines, &track, &settings.focus));
        let selected = review::select(candidates, source, &info, settings, &track, &lines);
        job.check()?;
        media::check_source(source, &info)?;
        if settings.low_power {
            self.guard.release();
        }
        job.progress(
            1.,
            &format!("{}: {} highlights", label(source), selected.len()),
        );
        Ok(selected)
    }
}

/// Normal mode covers short clips densely, then balances the strongest peaks
/// with samples distributed across longer recordings. Thorough mode keeps every
/// overlapping window. Start at the first picture: an audio-only opening is
/// still available for speech and padding, but has no visual evidence.
fn windows(track: &Track, settings: &Detection, first: f64) -> Vec<(f64, f64)> {
    const LENGTH: f64 = 12.;
    let duration = track.duration;
    if first >= duration {
        return Vec::new();
    }
    if duration - first <= LENGTH {
        return vec![(first, duration)];
    }
    let last = duration - LENGTH;
    let budget = (settings.limit * 4).clamp(24, 120);
    let needed = ((last - first) / 10.).ceil() as usize + 1;
    if settings.thorough || needed <= budget {
        let stride = (last - first) / (needed - 1) as f64;
        return (0..needed)
            .map(|i| {
                let start = first + i as f64 * stride;
                (start, (start + LENGTH).min(duration))
            })
            .collect();
    }
    let spread = budget / 2;
    let mut starts = (0..spread)
        .map(|i| first + (last - first) * i as f64 / (spread - 1) as f64)
        .collect::<Vec<_>>();
    for index in track.peaks(settings.sensitivity, budget * 2, 5.) {
        let start = (track.time(index) - LENGTH / 2.).clamp(first, last);
        if starts.iter().all(|s| (s - start).abs() > 4.) {
            starts.push(start);
        }
        if starts.len() >= budget {
            break;
        }
    }
    starts.sort_by(f64::total_cmp);
    starts
        .into_iter()
        .map(|s| (s, (s + LENGTH).min(duration)))
        .collect()
}

pub fn scan(
    tools: &Tools,
    profile: &Profile,
    roots: &[PathBuf],
    output: &Path,
    settings: &Detection,
    job: &Job,
) -> Result<Scan> {
    settings.validate()?;
    job.check()?;
    ensure!(!roots.is_empty(), "Add a recording or folder first");
    if settings.mode == Mode::Server {
        Service::connect(&settings.server, &settings.server_model)?;
    }
    for pkg in assets::required(profile, settings) {
        let status = pkg.status(profile);
        ensure!(
            status.installed,
            "{} is missing. Run setup before scanning.",
            status.name
        );
    }
    job.progress(0., "Finding recordings");
    let inputs = media::discover(roots, settings.recursive, output, &job.stop)?;
    if inputs.files.is_empty() {
        if let Some(reason) = inputs.errors.first() {
            bail!("No usable recordings. {reason}");
        }
        bail!("No supported recordings found. Choose a video or enable subfolders.");
    }
    let mut scan = Scan {
        inputs: roots.to_vec(),
        created: now(),
        settings: settings.clone(),
        files: inputs.files.len(),
        errors: inputs.errors,
        ..Default::default()
    };
    let mut director = Director::new(profile, settings);
    let scan_end = if settings.ears { 0.84 } else { 0.99 };
    let mut completed = 0;
    for (i, path) in inputs.files.iter().enumerate() {
        job.check()?;
        let part = job.part(0.01, scan_end).item(i, scan.files);
        match director.file(tools, path, &part) {
            Ok(clips) => {
                completed += 1;
                scan.clips.extend(clips);
            }
            Err(e) => {
                job.check()?;
                scan.errors.push(format!("{}: {e:#}", label(path)));
            }
        }
    }
    ensure!(
        completed > 0,
        "{}",
        scan.errors
            .last()
            .map_or("Could not scan the selected files", String::as_str)
    );
    if settings.ears
        && let Err(error) = director.reactions(tools, &mut scan.clips, &job.part(scan_end, 0.99))
    {
        job.check()?;
        scan.warnings.push(format!(
            "Audio reaction review stopped. Original picks retained. {error:#}"
        ));
    }
    director.guard.release();
    scan.backend = if director.backend.is_empty() {
        "Quick scan".into()
    } else {
        director.backend
    };
    scan.warnings = director.warnings.into_iter().chain(scan.warnings).collect();
    job.check()?;
    job.progress(
        1.,
        &format!(
            "Found {} highlights in {completed} recordings",
            scan.clips.len()
        ),
    );
    Ok(scan)
}

/// Create a manual cut even when the signal recording is flat or the local
/// model has elected to return no highlights.
pub fn manual(source: PathBuf, media: Media, start: f64, end: f64) -> Result<Clip> {
    let clip = Clip {
        source,
        media,
        start,
        end,
        peak: start.midpoint(end),
        reason: "Manual cut".into(),
        engine: crate::model::MANUAL_ENGINE.into(),
        focus_x: 0.5,
        keep: true,
        ..Default::default()
    };
    clip.validate()?;
    clip.media.check_video_end(end)?;
    Ok(clip)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::signals::Tick;
    #[test]
    fn review_schedule_is_bounded_and_thorough_mode_has_no_gaps() {
        let mut track = Track {
            ticks: vec![Tick::default(); 7200],
            duration: 3600.,
        };
        track.ticks[4200].audio = 1.;
        let mut settings = Detection::default();
        let sampled = windows(&track, &settings, 0.);
        assert_eq!(sampled.first().unwrap().0, 0.);
        assert_eq!(sampled.last().unwrap().1, 3600.);
        assert!(sampled.len() <= 48 && sampled.iter().any(|&(a, b)| a <= 2100.25 && b > 2100.25));
        let late = windows(&track, &settings, 45.);
        assert_eq!(late.first().unwrap().0, 45.);
        assert_eq!(late.last().unwrap().1, 3600.);
        settings.thorough = true;
        let full = windows(&track, &settings, 45.);
        assert_eq!(full.first().unwrap().0, 45.);
        assert_eq!(full.last().unwrap().1, 3600.);
        assert!(full.len() > 350 && full.windows(2).all(|p| p[0].1 >= p[1].0));
        track.duration = 3.5;
        assert_eq!(windows(&track, &settings, 0.), [(0., 3.5)]);
        assert_eq!(windows(&track, &settings, 1.), [(1., 3.5)]);
        assert!(windows(&track, &settings, 3.5).is_empty());
    }
}
