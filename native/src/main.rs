#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
#![forbid(unsafe_code)]

mod desktop;

use anyhow::{Result, ensure};
use clap::Parser;
use clipper_core::storage::Profile;
use eframe::egui;
use std::path::PathBuf;

#[derive(Parser)]
#[command(version, about = "Review and export local gameplay highlights")]
struct Args {
    /// Files or folders to open, without starting a scan.
    #[arg(conflicts_with = "scan_id")]
    inputs: Vec<PathBuf>,
    /// Open a saved scan from the native library.
    #[arg(long)]
    scan_id: Option<String>,
    /// Launch a clean workbench, render it and quit.
    #[arg(long)]
    smoke_test: bool,
    #[cfg(feature = "capture")]
    #[command(flatten)]
    capture: desktop::capture::Options,
}

fn main() {
    if let Err(error) = launch() {
        eprintln!("{error:#}");
        if !std::env::args_os().any(|a| a == "--smoke-test") {
            rfd::MessageDialog::new()
                .set_level(rfd::MessageLevel::Error)
                .set_title("Clipper could not open")
                .set_description(format!("{error:#}"))
                .show();
        }
        std::process::exit(1);
    }
}

fn launch() -> Result<()> {
    let args = Args::parse();
    ensure!(
        !args.smoke_test || (args.inputs.is_empty() && args.scan_id.is_none()),
        "Use --smoke-test without a recording or scan"
    );
    let scratch = args.smoke_test.then(tempfile::tempdir).transpose()?;
    let profile = match &scratch {
        Some(dir) => Profile::isolated(dir.path().to_owned()),
        None => Profile::discover()?,
    };
    let icon = image::load_from_memory(desktop::theme::ICON)?.into_rgba8();
    let title = format!("Clipper {}", clipper_core::VERSION);
    let viewport = egui::ViewportBuilder::default()
        .with_title(&title)
        .with_inner_size([1280., 840.])
        .with_min_inner_size([940., 640.])
        .with_active(!args.smoke_test)
        .with_drag_and_drop(true)
        .with_icon(egui::IconData {
            width: icon.width(),
            height: icon.height(),
            rgba: icon.into_raw(),
        });
    #[cfg(feature = "capture")]
    let viewport = args.capture.configure(viewport)?;
    let options = eframe::NativeOptions {
        viewport,
        centered: true,
        persist_window: false,
        ..Default::default()
    };
    eframe::run_native(
        "Clipper Native",
        options,
        Box::new(move |creation| {
            Ok(Box::new(desktop::Workbench::new(
                &creation.egui_ctx,
                profile,
                args,
            )))
        }),
    )
    .map_err(|error| anyhow::anyhow!("Window initialization failed: {error}"))
}
