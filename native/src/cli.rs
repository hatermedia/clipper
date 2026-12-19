#![forbid(unsafe_code)]

use anyhow::{Result, ensure};
use clap::{Args, Parser, Subcommand};
use clipper_core::{
    ai,
    assets::{self, Package},
    export,
    hardware::Capabilities,
    job::{self, Job, Stop},
    media::Tools,
    model::{
        Compute, Detection, Export, Format, Framing, Hardware, Mode, NAME_TEMPLATE, Speech, Vision,
    },
    scan,
    storage::Profile,
};
use std::path::{Path, PathBuf};

#[derive(Parser)]
#[command(
    name = "clipper",
    version,
    about = "Find and cut gameplay highlights on this computer"
)]
struct Cli {
    #[command(subcommand)]
    action: Action,
    /// Suppress progress on stderr. Machine-readable output always goes to stdout.
    #[arg(short, long, global = true)]
    quiet: bool,
}

#[derive(Subcommand)]
enum Action {
    /// Analyze files or folders. Results are saved to the local review library.
    Scan(ScanArgs),
    /// Edit one saved clip without touching the recording or earlier exports.
    Edit(EditArgs),
    /// Export kept clips from an existing library scan.
    Export {
        /// Scan ID from `clipper library`.
        id: String,
        /// Only export this one-based clip number, regardless of keep state.
        #[arg(long)]
        clip: Option<usize>,
        #[command(flatten)]
        output: OutputArgs,
    },
    /// Test video encoders with three real frames per codec and driver.
    #[command(alias = "gpu")]
    Doctor,
    /// List available optional downloads, sizes, licenses and install status.
    Models,
    /// Download and check just the selected packages. See `models` for terms.
    Setup {
        /// Install a verified copy of FFmpeg and ffprobe in the native profile.
        #[arg(long)]
        ffmpeg: bool,
        #[arg(long, value_enum)]
        model: Option<Vision>,
        #[arg(long, value_enum)]
        compute: Option<Compute>,
        #[arg(long, value_enum)]
        speech: Option<Speech>,
        /// Also install the LFM3 model for reaction audio.
        #[arg(long)]
        ears: bool,
        /// Verify the existing installation without downloading.
        #[arg(long)]
        verify: bool,
    },
    /// List models on a loopback-only OpenAI-compatible server.
    ServerModels { address: String },
    /// Read a catalog or one complete scan by ID.
    Library {
        id: Option<String>,
        /// List archived scans that can be restored.
        #[arg(long, conflicts_with = "id")]
        archived: bool,
    },
    /// Move a scan to the archive; keep the recordings and exported files.
    Archive {
        id: String,
        /// The revision shown by `clipper library`.
        #[arg(long)]
        revision: u64,
    },
    /// Return a scan from the archive without replacing any active record.
    Restore {
        id: String,
        /// The revision shown by `clipper library --archived`.
        #[arg(long)]
        revision: u64,
    },
    /// Copy the review history from a Clipper 0.9 library.json.
    Import { library: PathBuf },
    /// Inspect an existing recording without decoding the whole file.
    Probe { source: PathBuf },
    /// Cut one interval, specified in seconds, without running a scan.
    Cut {
        source: PathBuf,
        #[arg(long, default_value_t = 0.)]
        start: f64,
        #[arg(long)]
        end: f64,
        #[command(flatten)]
        output: OutputArgs,
    },
}

#[derive(Args)]
struct EditArgs {
    /// Scan ID from `clipper library`.
    id: String,
    /// Revision of the scan you reviewed.
    #[arg(long)]
    revision: u64,
    /// One-based clip number within the scan.
    #[arg(long)]
    clip: usize,
    /// New start time in the source recording, in seconds.
    #[arg(long)]
    start: Option<f64>,
    /// New end time in the source recording, in seconds.
    #[arg(long)]
    end: Option<f64>,
    /// Restore both bounds from before the first trim.
    #[arg(long, conflicts_with_all = ["start", "end"])]
    reset_range: bool,
    /// Include this clip in the next kept export (true or false).
    #[arg(long)]
    keep: Option<bool>,
    /// Replace the review note. Use an empty value to clear it.
    #[arg(long)]
    note: Option<String>,
    /// Replace the comma-separated tags.
    #[arg(long)]
    tags: Option<String>,
}

impl EditArgs {
    fn run(self, profile: &Profile) -> Result<()> {
        ensure!(
            self.reset_range
                || self.start.is_some()
                || self.end.is_some()
                || self.keep.is_some()
                || self.note.is_some()
                || self.tags.is_some(),
            "Specify a range, --reset-range, --keep, --note or --tags"
        );
        let mut scan = profile.load(&self.id)?;
        ensure!(
            scan.revision == self.revision,
            "This scan changed. Review the latest revision with `clipper library {}`.",
            self.id
        );
        ensure!(
            (1..=scan.clips.len()).contains(&self.clip),
            "Clip number is outside the scan"
        );
        let clip = &mut scan.clips[self.clip - 1];
        if self.reset_range {
            let original = clip.original();
            clip.set_range(original.start, original.end)?;
        } else if self.start.is_some() || self.end.is_some() {
            clip.set_range(
                self.start.unwrap_or(clip.start),
                self.end.unwrap_or(clip.end),
            )?;
        }
        if let Some(keep) = self.keep {
            clip.keep = keep;
        }
        if let Some(text) = self.note {
            ensure!(
                text.chars().count() <= 5000,
                "Limit the note to 5000 characters"
            );
            clip.note = text;
        }
        if let Some(tags) = self.tags {
            ensure!(tags.chars().count() <= 500, "Limit tags to 500 characters");
            clip.tags = tags;
        }
        let range = clip.range();
        let keep = clip.keep;
        profile.save(&mut scan)?;
        print_json(&serde_json::json!({
            "id":scan.id, "revision":scan.revision, "clip":self.clip, "range":range, "keep":keep
        }))
    }
}

#[derive(Args)]
struct ScanArgs {
    #[arg(required = true)]
    inputs: Vec<PathBuf>,
    /// signals: local audio/motion. director: managed model. server: loopback only.
    #[arg(long, value_enum, default_value = "signals")]
    mode: Mode,
    #[arg(long, value_enum, default_value = "qwen")]
    model: Vision,
    #[arg(long, value_enum, default_value = "auto")]
    compute: Compute,
    #[arg(long, default_value = "http://127.0.0.1:1234")]
    server: String,
    #[arg(long, default_value = "")]
    server_model: String,
    /// Padding before the event, in seconds.
    #[arg(long, default_value_t = 8.)]
    before: f64,
    /// Padding after the event, in seconds.
    #[arg(long, default_value_t = 5.)]
    after: f64,
    /// More sensitive scans keep weaker events.
    #[arg(long, default_value_t = 50)]
    sensitivity: u8,
    /// Maximum highlights per input file.
    #[arg(long, default_value_t = 12)]
    limit: usize,
    #[arg(short, long)]
    recursive: bool,
    /// Exclude this output folder from recursive discovery.
    #[arg(long)]
    exclude: Option<PathBuf>,
    /// Review every overlapping AI window in long recordings.
    #[arg(long)]
    thorough: bool,
    #[arg(long)]
    low_power: bool,
    /// Allow AI work while a known game is running.
    #[arg(long)]
    ignore_games: bool,
    /// Transcribe speech using a previously installed local model.
    #[arg(long, value_enum)]
    speech: Option<Speech>,
    #[arg(long, default_value = "en")]
    language: String,
    /// Analyze reactions with LFM3 after selecting highlights.
    #[arg(long)]
    ears: bool,
    /// One-based audio track for analysis.
    #[arg(long, default_value_t = 1)]
    track: usize,
    /// AI editing preference or literal phrase to find in transcribed speech.
    #[arg(long, default_value = "")]
    focus: String,
    /// Only print the scan JSON, without reading or changing the library.
    #[arg(long)]
    no_library: bool,
}

impl ScanArgs {
    fn run(self, profile: &Profile, job: &Job) -> Result<()> {
        let settings = Detection {
            mode: self.mode,
            model: self.model,
            compute: self.compute,
            server: self.server,
            server_model: self.server_model,
            before: self.before,
            after: self.after,
            sensitivity: self.sensitivity,
            limit: self.limit,
            recursive: self.recursive,
            thorough: self.thorough,
            low_power: self.low_power,
            game_guard: !self.ignore_games,
            transcribe: self.speech.is_some(),
            speech: self.speech.unwrap_or_default(),
            language: self.language,
            ears: self.ears,
            track: self
                .track
                .checked_sub(1)
                .ok_or_else(|| anyhow::anyhow!("Audio tracks begin at 1"))?,
            focus: self.focus,
        };
        let exclude = self.exclude.as_deref().unwrap_or_else(|| Path::new(""));
        let mut result = scan::scan(
            &Tools::locate()?,
            profile,
            &self.inputs,
            exclude,
            &settings,
            &job.part(0., 0.98),
        )?;
        if !self.no_library {
            profile.inherit(&mut result, job)?;
            job.check()?;
            profile.save(&mut result)?;
        }
        job.progress(1., "Scan complete");
        print_json(&result)?;
        ensure!(
            result.errors.is_empty(),
            "One or more files could not be scanned. See errors in the JSON report."
        );
        Ok(())
    }
}

#[derive(Args)]
struct OutputArgs {
    /// Destination folder. Name collisions get a numeric suffix.
    #[arg(short, long)]
    output: PathBuf,
    #[arg(long, value_enum, default_value = "copy")]
    format: Format,
    #[arg(long, value_enum, default_value = "auto")]
    hardware: Hardware,
    #[arg(long, value_enum, default_value = "action")]
    framing: Framing,
    /// 12 to 36 (lower is higher quality). Ignored for lossless cuts.
    #[arg(long, default_value_t = 20, value_parser = clap::value_parser!(u8).range(12..=36))]
    quality: u8,
    #[arg(long, default_value = NAME_TEMPLATE)]
    template: String,
    /// Write the scan transcript as .srt, even if you exclude its audio.
    #[arg(long)]
    subtitles: bool,
    /// Leave all audio out of the exported video.
    #[arg(long)]
    mute: bool,
    /// Export only this audio track (1-32). By default all tracks are kept.
    #[arg(long, conflicts_with = "mute", value_parser = clap::value_parser!(u8).range(1..=32))]
    audio_track: Option<u8>,
}

impl OutputArgs {
    fn options(self) -> Export {
        Export {
            folder: self.output,
            format: self.format,
            hardware: self.hardware,
            framing: self.framing,
            quality: self.quality,
            template: self.template,
            subtitles: self.subtitles,
            mute: self.mute,
            audio_track: self.audio_track,
        }
    }
}

fn print_json(value: &impl serde::Serialize) -> Result<()> {
    println!("{}", serde_json::to_string_pretty(value)?);
    Ok(())
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let stop = Stop::default();
    let signal = stop.clone();
    let runtime = job::runtime()?;
    std::thread::spawn(move || {
        if runtime.block_on(tokio::signal::ctrl_c()).is_ok() {
            signal.cancel();
        }
    });
    let job = Job::new(stop, move |p, message| {
        if !cli.quiet {
            eprintln!("{:3.0}%  {message}", p * 100.);
        }
    });
    let profile = Profile::discover()?;
    match cli.action {
        Action::Scan(args) => args.run(&profile, &job),
        Action::Edit(args) => args.run(&profile),
        Action::Export { id, clip, output } => {
            let mut scan = profile.load(&id)?;
            let selected = match clip {
                Some(n) if n > 0 && n <= scan.clips.len() => vec![n - 1],
                Some(_) => anyhow::bail!("Clip number is outside the scan"),
                None => scan
                    .clips
                    .iter()
                    .enumerate()
                    .filter_map(|(i, c)| c.keep.then_some(i))
                    .collect(),
            };
            let report = export::batch(
                &Tools::locate()?,
                &profile,
                &mut scan,
                &selected,
                &output.options(),
                &job,
            )?;
            print_json(&report)?;
            ensure!(!report.cancelled, "Export cancelled");
            ensure!(
                report.errors.is_empty(),
                "Some clips could not be exported. See errors in the JSON report."
            );
            ensure!(
                report.history_error.is_none(),
                "Files were saved, but the library could not be updated. See history_error in the JSON report."
            );
            Ok(())
        }
        Action::Doctor => print_json(&Capabilities::probe(&Tools::locate()?, &job)?),
        Action::Probe { source } => {
            print_json(&Tools::locate()?.probe(&source.canonicalize()?, &job.stop)?)
        }
        Action::Library { archived: true, .. } => print_json(&profile.archived()?),
        Action::Library { id: None, .. } => print_json(&profile.list()?),
        Action::Library { id: Some(id), .. } => print_json(&profile.load(&id)?),
        Action::Archive { id, revision } => {
            profile.archive(&id, revision)?;
            print_json(&serde_json::json!({"archived": id, "revision": revision}))
        }
        Action::Restore { id, revision } => print_json(&profile.restore(&id, revision)?),
        Action::Import { library } => print_json(&profile.import(&library, &job)?),
        Action::Models => print_json(&assets::all(&profile)),
        Action::ServerModels { address } => print_json(&ai::server_models(&address, &job.stop)?),
        Action::Setup {
            ffmpeg,
            model,
            compute,
            speech,
            ears,
            verify,
        } => {
            let mut packages = Vec::new();
            if ffmpeg {
                packages.push(Package::Ffmpeg);
            }
            if model.is_some() || compute.is_some() || ears {
                packages.push(Package::Runtime(assets::backend(
                    &profile,
                    compute.unwrap_or_default(),
                )));
            }
            if let Some(model) = model {
                packages.push(Package::Model(model));
            }
            if ears && model != Some(Vision::Lite) {
                packages.push(Package::Model(Vision::Lite));
            }
            if let Some(speech) = speech {
                packages.extend([Package::Whisper, Package::Speech(speech)]);
            }
            ensure!(
                !packages.is_empty(),
                "Choose --ffmpeg, --model, --compute, --speech or --ears. Run `clipper models` for details."
            );
            if verify {
                for (i, package) in packages.iter().enumerate() {
                    package.verify(&profile, &job.item(i, packages.len()))?;
                }
            } else {
                if !cli.quiet {
                    for pkg in &packages {
                        let detail = pkg.status(&profile);
                        if !detail.installed {
                            eprintln!(
                                "{}: {} / {} ({})",
                                detail.name,
                                assets::size(detail.bytes),
                                detail.license,
                                detail.terms
                            );
                        }
                    }
                }
                assets::setup(&profile, &packages, &job)?;
            }
            print_json(
                &packages
                    .into_iter()
                    .map(|p| p.status(&profile))
                    .collect::<Vec<_>>(),
            )
        }
        Action::Cut {
            source,
            start,
            end,
            output,
        } => {
            let tools = Tools::locate()?;
            ensure!(
                start.is_finite() && end.is_finite() && start >= 0. && end > start,
                "Use 0 <= start < end, in seconds"
            );
            let source = source.canonicalize()?;
            let media = tools.probe(&source, &job.stop)?;
            let clip = scan::manual(source, media, start, end)?;
            let options = output.options();
            let caps = options.capabilities(&tools, &job.part(0., 0.1))?;
            print_json(&export::render(
                &tools,
                &clip,
                1,
                &options,
                &caps,
                &job.part(0.1, 1.),
            )?)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::CommandFactory;
    #[test]
    fn commands_are_consistent() {
        Cli::command().debug_assert();
    }

    #[test]
    fn export_track_is_one_based_and_exclusive_with_mute() {
        let parse = |extra: &[&str]| {
            Cli::try_parse_from(
                ["clipper", "cut", "demo.mp4", "--end", "4", "-o", "out"]
                    .into_iter()
                    .chain(extra.iter().copied()),
            )
        };
        assert!(parse(&["--audio-track", "2"]).is_ok());
        assert!(parse(&["--audio-track", "0"]).is_err());
        assert!(parse(&["--audio-track", "33"]).is_err());
        assert!(parse(&["--audio-track", "1", "--mute"]).is_err());
    }
}
