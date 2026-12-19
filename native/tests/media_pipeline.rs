//! Real FFmpeg tests. Set CLIPPER_MEDIA_TESTS=1 to make missing tools fatal.
use anyhow::Result;
use clipper_core::{
    export,
    hardware::Capabilities,
    job::{self, Job},
    media::{self, Tools},
    model::{Clip, Export, Format, Hardware, Line},
};
use std::{fs, path::Path};

fn ffmpeg() -> Option<Tools> {
    match Tools::locate() {
        Ok(tools) => Some(tools),
        Err(error) if std::env::var_os("CLIPPER_MEDIA_TESTS").is_some() => panic!("{error}"),
        Err(_) => None,
    }
}

fn recording(tools: &Tools, folder: &Path) -> Result<Clip> {
    let source = folder.join("Round 1 - test [20%] + 名.mp4");
    let mut cmd = tools.ff();
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=480x270:rate=15:duration=5",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=800:sample_rate=48000:duration=5",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-preset",
        "ultrafast",
        "-g",
        "15",
        "-c:a",
        "aac",
    ]);
    job::run(cmd.arg(&source), &Default::default(), 30)?;
    let media = tools.probe(&source, &Default::default())?;
    assert_eq!(
        (media.width, media.height, media.audio_tracks),
        (480, 270, 1)
    );
    Ok(Clip {
        source,
        media,
        start: 1.05,
        end: 2.55,
        peak: 1.8,
        focus_x: 0.49,
        focus_path: vec![[0., 0.25], [0.75, 0.65], [1.5, 0.48]],
        transcript: vec![Line {
            start: 1.5,
            end: 3.,
            text: "What a save!".into(),
        }],
        keep: true,
        ..Default::default()
    })
}

#[test]
fn video_and_audio_survive_real_cuts_and_cpu_fallback() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let clip = recording(&tools, root.path())?;
    let job = Job::default();
    let caps = Capabilities::default();
    let mut options = Export {
        folder: root.path().join("exports"),
        ..Default::default()
    };
    let frame = tools.frame(&clip.source, clip.peak, &job.stop)?;
    assert_eq!(image::load_from_memory(&frame)?.width(), 960);
    let sheet = tools.sheet(&clip.source, clip.start, clip.end, &job.stop)?;
    assert_eq!(image::load_from_memory(&sheet)?.width(), 1252);
    let copied = export::render(&tools, &clip, 1, &options, &caps, &job)?;
    assert_eq!(copied.encoder, "copy");
    let check = tools.probe(&copied.path, &job.stop)?;
    assert_eq!(check.audio_tracks, 1);
    assert!(check.duration >= 1.45 && check.duration < 3.);

    options.format = Format::Vertical;
    options.hardware = Hardware::Amf;
    options.subtitles = true;
    let output = export::render(&tools, &clip, 1, &options, &caps, &job)?;
    assert_ne!(copied.path, output.path);
    assert_eq!(output.encoder, "libx264");
    assert!(output.warning.contains("AMF") && output.warning.contains("CPU"));
    let check = tools.probe(&output.path, &job.stop)?;
    assert_eq!(
        (check.width, check.height, check.audio_tracks),
        (1080, 1920, 1)
    );
    assert!((check.duration - 1.5).abs() < 0.12);
    assert!(
        fs::read_to_string(output.subtitles.unwrap())?.contains("00:00:00,450 --> 00:00:01,500")
    );
    options.mute = true;
    options.format = Format::H264;
    options.hardware = Hardware::Cpu;
    options.subtitles = false;
    let silent = export::render(&tools, &clip, 1, &options, &caps, &job)?;
    assert_eq!(tools.probe(&silent.path, &job.stop)?.audio_tracks, 0);
    assert!(media::check_source(&clip.source, &clip.media).is_ok());
    fs::write(&clip.source, "changed")?;
    assert!(export::render(&tools, &clip, 1, &options, &caps, &job).is_err());
    fs::remove_file(&clip.source)?;
    assert!(export::render(&tools, &clip, 1, &options, &caps, &job).is_err());
    assert_eq!(fs::read_dir(options.folder)?.count(), 4);
    Ok(())
}
