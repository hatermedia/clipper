//! Inspect raw vision readings on a local recording, including rejected
//! windows. Nothing is downloaded or added to the review library.
use anyhow::{Result, ensure};
use clap::Parser;
use clipper_core::{
    ai::Service,
    assets,
    job::Job,
    media::Tools,
    model::{Compute, Detection, Mode, Vision},
    review::supported_event,
    storage::Profile,
};
use serde_json::json;
use std::{fs::File, path::PathBuf, time::Instant};

#[derive(Parser)]
struct Args {
    #[arg(long, value_enum, default_value = "qwen")]
    model: Vision,
    #[arg(long, value_enum, default_value = "auto")]
    compute: Compute,
    #[arg(long, default_value_t = 12)]
    seconds: u32,
    #[arg(long, default_value_t = 10)]
    stride: u32,
    #[arg(long, default_value = "")]
    focus: String,
    /// Local JSON output. May include text from the recorded footage.
    #[arg(long)]
    output: PathBuf,
    #[arg(required = true)]
    files: Vec<PathBuf>,
}

fn main() -> Result<()> {
    let args = Args::parse();
    ensure!(
        (1..=60).contains(&args.seconds) && (1..=60).contains(&args.stride),
        "Use a 1 to 60 second window and stride"
    );
    ensure!(!args.output.try_exists()?, "Choose a new output path");
    let job = Job::default();
    let tools = Tools::locate()?;
    let profile = Profile::discover()?;
    let settings = Detection {
        mode: Mode::Director,
        model: args.model,
        compute: args.compute,
        focus: args.focus,
        ..Default::default()
    };
    settings.validate()?;
    let launch = assets::launch(&profile, &settings, args.model, &job)?;
    let service = Service::launch(&launch, &job.stop)?;
    let mut rows = Vec::new();
    let mut errors = 0;
    for (file, source) in args.files.iter().enumerate() {
        let path = source.canonicalize()?;
        let info = tools.probe(&path, &job.stop)?;
        let mut start = 0.;
        loop {
            let end = (start + f64::from(args.seconds)).min(info.duration);
            let now = Instant::now();
            let reading = tools
                .sheet(&path, &info, start, end, &job.stop)
                .and_then(|sheet| service.review(&sheet, &settings.focus, &job.stop));
            // Test the text gate in isolation. The scanner also checks measured
            // motion for "play", score, overlap and per-file budget.
            let mut row = json!({"file":file,"start":start,"end":end,
                "seconds":now.elapsed().as_secs_f32()});
            match reading {
                Ok(reading) => {
                    row["label"] = json!(supported_event(&reading, 1.));
                    row["reply"] = json!(reading);
                }
                Err(error) => {
                    errors += 1;
                    row["error"] = json!(format!("{error:#}"));
                }
            }
            rows.push(row);
            if end >= info.duration || start + f64::from(args.stride) >= info.duration - 0.1 {
                break;
            }
            start += f64::from(args.stride);
        }
    }
    let summary = json!({"model":args.model.label(),"backend":service.backend,"window":args.seconds,"stride":args.stride,"files":args.files.len(),"windows":rows.len(),"errors":errors});
    println!("{summary}");
    serde_json::to_writer_pretty(
        File::create_new(args.output)?,
        &json!({"summary":summary,"cases":rows}),
    )?;
    ensure!(
        errors == 0,
        "{errors} failed windows. See the saved report."
    );
    Ok(())
}
