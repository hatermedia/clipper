//! Reproducible smoke benchmark. All models see the same six-panel drive and
//! eight labelled HUD variations (23 with --extended). No local recording or
//! scan is opened.
use anyhow::{Context, Result, ensure};
use clap::Parser;
use clipper_core::{
    ai::{Launch, Service},
    assets,
    job::{self, Job, Stop},
    media::Tools,
    model::{Compute, Detection, Mode, Vision},
    review::supported_event,
    storage::Profile,
};
use serde_json::json;
use std::{
    fs::File,
    path::{Path, PathBuf},
    thread,
    time::{Duration, Instant},
};

#[derive(Parser)]
struct Args {
    /// Override the installed packages for local candidate comparisons.
    #[arg(long, requires_all = ["weights", "projector"])]
    exe: Option<PathBuf>,
    #[arg(long, requires = "exe")]
    weights: Option<PathBuf>,
    #[arg(long, requires = "exe")]
    projector: Option<PathBuf>,
    #[arg(long, value_enum)]
    model: Vision,
    /// Label different weights evaluated with the chosen model's memory guard.
    #[arg(long)]
    candidate: Option<String>,
    /// Include a second set of smaller, compression-affected HUD messages.
    #[arg(long)]
    extended: bool,
    #[arg(long, value_enum)]
    compute: Compute,
    #[arg(long, default_value_t = 1)]
    rounds: u8,
    #[arg(long)]
    output: PathBuf,
    /// Sample whole-device VRAM on NVIDIA systems only.
    #[arg(long)]
    smi: bool,
}

// banner, first panel, duration in panels, expected event, expected evidence
type Case = (&'static str, u8, u8, &'static str, &'static str);
const CASES: &[Case] = &[
    ("", 0, 0, "none", ""),
    ("ROUND WON", 4, 3, "round_win", "won"),
    ("BLUE SCORED!", 3, 2, "goal", "scored"),
    ("MATCH POINT", 2, 3, "none", ""),
    ("ROUND LOST", 5, 2, "round_loss", "lost"),
    ("DOUBLE KILL", 2, 2, "multikill", "double"),
    ("EPIC SAVE", 4, 1, "save", "save"),
    ("CAPTURE COMPLETE", 3, 4, "objective", "capture"),
    ("PRESS TO CONTINUE", 1, 6, "none", ""),
];

const COMPACT: &[Case] = &[
    ("DEFEAT", 5, 2, "round_loss", "defeat"),
    ("ORANGE SCORED!", 4, 2, "goal", "scored"),
    ("OVERTIME", 2, 5, "none", ""),
    ("TRIPLE KILL", 3, 1, "multikill", "triple"),
    ("SAVE +50", 4, 2, "save", "save"),
    ("REPLAY", 1, 6, "none", ""),
    ("VICTORY", 3, 4, "round_win", "victory"),
    ("OBJECTIVE SECURED", 2, 2, "objective", "secured"),
    ("MATCH STARTING", 1, 3, "none", ""),
    ("GOAL +100", 2, 3, "goal", "goal"),
    ("CHOOSE LOADOUT", 2, 5, "none", ""),
    ("QUAD KILL", 5, 2, "multikill", "quad"),
    ("SPECTATING", 1, 6, "none", ""),
    ("ROUND VICTORY", 4, 3, "round_win", "victory"),
    ("MISSION FAILED", 6, 1, "round_loss", "failed"),
];

fn sheets(tools: &Tools, repo: &Path, cases: &[Case]) -> Result<Vec<Vec<u8>>> {
    let mut all = Vec::new();
    for (index, &(banner, first, len, _, _)) in cases.iter().enumerate() {
        let compact = index >= CASES.len();
        let mut cmd = tools.ff();
        cmd.current_dir(repo)
            .args(["-i", "native/fixtures/drive.jpg"]);
        let mut filters = vec!["format=yuv444p".to_owned()];
        for panel in first..first + len {
            let x = (panel - 1) % 3;
            let y = (panel - 1) / 3;
            let style = if compact {
                "fontcolor=0xffe5ae:fontsize=16:box=1:boxborderw=4:boxcolor=0x102433@0.72"
            } else {
                "fontcolor=white:fontsize=26:box=1:boxborderw=9:boxcolor=0x102433@0.92"
            };
            let top = if compact {
                [35, 115, 176][index % 3]
            } else {
                67
            };
            filters.push(format!("drawtext=fontfile=src/clipper/assets/fonts/Inter-Bold.ttf:text='{banner}':{style}:x={}+(416-text_w)/2:y={}",
                usize::from(x)*418, usize::from(y)*236+top));
        }
        cmd.args([
            "-vf",
            &filters.join(","),
            "-frames:v",
            "1",
            "-q:v",
            if compact { "6" } else { "2" },
            "-vcodec",
            "mjpeg",
            "-f",
            "image2pipe",
            "pipe:1",
        ]);
        all.push(job::capture(&mut cmd, &Stop::default(), 20, 4_000_000)?);
    }
    Ok(all)
}

fn gpu_used() -> Option<u64> {
    let bytes = job::capture(
        job::command("nvidia-smi").args([
            "-i",
            "0",
            "--query-gpu=memory.used",
            "--format=csv,noheader,nounits",
        ]),
        &Stop::default(),
        5,
        4096,
    )
    .ok()?;
    std::str::from_utf8(&bytes).ok()?.trim().parse().ok()
}

fn main() -> Result<()> {
    let args = Args::parse();
    ensure!(args.rounds > 0, "Choose at least one round");
    ensure!(!args.output.try_exists()?, "Choose a new output path");
    let repo = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let mut cases = CASES.to_vec();
    if args.extended {
        cases.extend_from_slice(COMPACT);
    }
    let sheets = sheets(&Tools::locate()?, repo, &cases)?;
    let launch = if let (Some(exe), Some(weights), Some(projector)) =
        (args.exe, args.weights, args.projector)
    {
        Launch {
            exe: exe.canonicalize()?,
            weights: weights.canonicalize()?,
            projector: projector.canonicalize()?,
            vision: args.model,
            compute: args.compute,
            threads: 6,
        }
    } else {
        let settings = Detection {
            mode: Mode::Director,
            model: args.model,
            compute: args.compute,
            ..Default::default()
        };
        assets::launch(
            &Profile::discover()?,
            &settings,
            args.model,
            &Job::default(),
        )?
    };
    let stop = Stop::default();
    let baseline = args.smi.then(gpu_used).flatten();
    let signal = stop.clone();
    let sampler = thread::spawn(move || {
        let mut peak = baseline;
        while baseline.is_some() && !signal.cancelled() {
            peak = peak.max(gpu_used());
            thread::sleep(Duration::from_millis(160));
        }
        peak
    });
    let start = Instant::now();
    let service = Service::launch(&launch, &stop)?;
    let startup = start.elapsed().as_secs_f32();
    let mut rows = Vec::new();
    let mut times = Vec::new();
    let (mut valid, mut classified, mut grounded, mut timed) = (0, 0, 0, 0);
    let (mut hits, mut false_alarms, mut misses, mut wrong_kind) = (0, 0, 0, 0);
    for pass in 0..args.rounds {
        for (i, &(banner, first, _, expected, quote)) in cases.iter().enumerate() {
            let now = Instant::now();
            let reply = service.review(&sheets[i], "", &stop);
            let seconds = now.elapsed().as_secs_f32();
            let mut row = json!({"case":banner,"expected":expected,"first":first,"seconds":seconds,"round":pass+1});
            match reply {
                Ok(reading) => {
                    valid += 1;
                    let correct = reading.kind == expected;
                    let proof = correct && reading.evidence.to_ascii_lowercase().contains(quote);
                    classified += usize::from(correct);
                    grounded += usize::from(proof);
                    timed += usize::from(
                        proof
                            && if expected == "none" {
                                reading.frame == 0
                            } else {
                                reading.frame == first
                            },
                    );
                    let label = supported_event(&reading, 1.);
                    match (expected == "none", label.is_some(), correct) {
                        (true, true, _) => false_alarms += 1,
                        (false, false, _) => misses += 1,
                        (false, true, false) => wrong_kind += 1,
                        (false, true, true) => hits += 1,
                        _ => (),
                    }
                    row["label"] = json!(label);
                    row["reply"] = json!(reading);
                    row["correct"] = json!(correct);
                    row["proof"] = json!(proof);
                    times.push(seconds);
                }
                Err(e) => row["error"] = json!(format!("{e:#}")),
            }
            eprintln!("{row}");
            rows.push(row);
        }
    }
    stop.cancel();
    let peak = sampler.join().unwrap_or_default();
    let backend = service.backend.clone();
    drop(service);
    let first_seconds = times.first().copied();
    if !times.is_empty() {
        times.remove(0);
    }
    times.sort_by(f32::total_cmp);
    let median = match times.len() {
        0 => None,
        n if n % 2 == 0 => Some(times[n / 2 - 1].midpoint(times[n / 2])),
        n => Some(times[n / 2]),
    };
    let mut result = json!({"model":args.candidate.as_deref().unwrap_or_else(||args.model.label()),"backend":backend,"startup":startup,
        "idle_mib":baseline,"peak_mib":peak,"first_seconds":first_seconds,"median_warm_seconds":median,
        "valid":valid,"classified":classified,"grounded":grounded,"timed":timed,"count":rows.len(),
        "gate":{"hits":hits,"misses":misses,"false_alarms":false_alarms,"wrong_kind":wrong_kind}});
    println!("{result}");
    result["cases"] = json!(rows);
    serde_json::to_writer_pretty(File::create_new(&args.output)?, &result)
        .context("Saving benchmark report")?;
    ensure!(valid > 0, "No valid responses");
    Ok(())
}
