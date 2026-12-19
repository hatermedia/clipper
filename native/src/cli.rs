#![forbid(unsafe_code)]

use anyhow::{Result, ensure};
use clap::{Args, Parser, Subcommand};
use clipper_core::{
    export,
    hardware::Capabilities,
    job::Job,
    media::Tools,
    model::{Clip, Export, Format, Framing, Hardware, NAME_TEMPLATE},
};
use std::path::PathBuf;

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
    /// Test video encoders with three real frames per codec and driver.
    #[command(alias = "gpu")]
    Doctor,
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
    /// Write a matching .srt when the scan contains transcription.
    #[arg(long)]
    subtitles: bool,
    #[arg(long)]
    mute: bool,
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
        }
    }
}

fn print_json(value: &impl serde::Serialize) -> Result<()> {
    println!("{}", serde_json::to_string_pretty(value)?);
    Ok(())
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let job = Job::new(Default::default(), move |p, message| {
        if !cli.quiet {
            eprintln!("{:3.0}%  {message}", p * 100.);
        }
    });
    let tools = Tools::locate()?;
    match cli.action {
        Action::Doctor => print_json(&Capabilities::probe(&tools, &job)?),
        Action::Probe { source } => print_json(&tools.probe(&source.canonicalize()?, &job.stop)?),
        Action::Cut {
            source,
            start,
            end,
            output,
        } => {
            ensure!(
                start.is_finite() && end.is_finite() && start >= 0. && end > start,
                "Use 0 <= start < end, in seconds"
            );
            let source = source.canonicalize()?;
            let media = tools.probe(&source, &job.stop)?;
            let clip = Clip {
                source,
                media,
                start,
                end,
                peak: start.midpoint(end),
                keep: true,
                ..Default::default()
            };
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
}
