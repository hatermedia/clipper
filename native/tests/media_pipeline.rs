//! Real FFmpeg tests. Set CLIPPER_MEDIA_TESTS=1 to make missing tools fatal.
use anyhow::Result;
use clipper_core::{
    export,
    hardware::Capabilities,
    job::{self, Job, Stop},
    media::{self, Tools},
    model::{Clip, Detection, Export, Format, Framing, Hardware, Line, Mode, Scan},
    preview, scan,
    storage::Profile,
    workflow::Request,
};
use std::{
    fs,
    io::{BufRead, BufReader, Read, Write},
    net::TcpListener,
    path::Path,
    thread,
    time::{Duration, Instant},
};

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
fn preview_uses_the_same_seek_and_end_for_sound_and_picture() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let clip = recording(&tools, root.path())?;
    let stop = Default::default();
    for at in [clip.start, 1.307, clip.end - 0.35] {
        let mut frames = 0;
        let mut samples = 0;
        let mut audible = false;
        preview::video(&tools, &clip, at, &stop, |frame| {
            assert_eq!(frame.number, frames);
            assert_eq!(frame.size, [960, 540]);
            assert_eq!(frame.rgb.len(), 960 * 540 * 3);
            frames += 1;
            Ok(())
        })?;
        preview::audio(&tools, &clip, 0, at, &stop, |packet| {
            assert!(packet.iter().all(|v| v.is_finite()));
            samples += packet.len();
            audible |= packet.iter().any(|v| v.abs() > 0.01);
            Ok(())
        })?;
        let video_time = frames as f64 / f64::from(preview::FPS);
        let audio_time =
            samples as f64 / f64::from(preview::AUDIO_HZ * u32::from(preview::CHANNELS));
        assert!(audible && (clip.end - at - audio_time).abs() < 0.025);
        assert!((video_time - audio_time).abs() < 0.08);
    }
    assert!(preview::audio(&tools, &clip, 1, clip.start, &stop, |_| Ok(())).is_err());
    Ok(())
}

fn preview_onset(
    tools: &Tools,
    clip: &Clip,
    track: usize,
    at: f64,
    stop: &Stop,
) -> Result<Option<f64>> {
    let mut samples = Vec::new();
    preview::audio(tools, clip, track, at, stop, |packet| {
        samples.extend(packet);
        Ok(())
    })?;
    let rate = f64::from(preview::AUDIO_HZ) * f64::from(preview::CHANNELS);
    assert!((samples.len() as f64 / rate - (clip.end - at)).abs() < 0.025);
    Ok(samples
        .iter()
        .position(|v| v.abs() > 0.02)
        .map(|i| i as f64 / rate))
}

#[test]
fn delayed_audio_stays_on_the_video_clock_through_analysis_preview_and_export() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let profile = Profile::isolated(root.path().join("profile"));
    let job = Job::default();
    let source = root.path().join("late microphone.mkv");
    let mut cmd = tools.ff();
    // The tone is 2.1s into the audio stream, which starts 3s into the video.
    // There are no audio packets at all during the first three seconds.
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "color=black:size=320x180:rate=12:duration=12",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=800:sample_rate=16000:duration=9",
        "-af",
        "volume=0:enable='not(between(t,2.05,2.37))',asetpts=PTS+3/TB",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-preset",
        "ultrafast",
        "-c:a",
        "pcm_s16le",
    ]);
    job::run(cmd.arg(&source), &job.stop, 30)?;
    let options = Export {
        folder: root.path().join("exports"),
        format: Format::H264,
        hardware: Hardware::Cpu,
        ..Default::default()
    };
    let settings = Detection {
        before: 4.25,
        after: 1.25,
        ..Default::default()
    };
    let scan = scan::scan(
        &tools,
        &profile,
        std::slice::from_ref(&source),
        &options.folder,
        &settings,
        &job,
    )?;
    assert_eq!(scan.clips.len(), 1);
    let clip = &scan.clips[0];
    assert_eq!((clip.start, clip.peak, clip.end), (1., 5.25, 6.5));
    // Speech chunks and the five-second reaction sample use this mono decode.
    for (start, length) in [(0., 12.), (1.2, 5.), (clip.peak - 2., 5.)] {
        let mut cmd = tools.audio(&source, &clip.media, 0, start, length);
        let raw = job::capture(cmd.args(["-f", "s16le", "pipe:1"]), &job.stop, 30, 400_000)?;
        assert_eq!(raw.len(), (length * 32_000.) as usize);
        let first = raw
            .chunks_exact(2)
            .position(|v| i16::from_le_bytes([v[0], v[1]]).unsigned_abs() > 512)
            .expect("expected the tone");
        let at = start + first as f64 / 16_000.;
        assert!(
            (5.05..5.13).contains(&at),
            "tone at {at} after seek to {start}"
        );
    }
    let onset = |clip: &Clip, at| preview_onset(&tools, clip, 0, at, &job.stop);
    for at in [clip.start, 4.13] {
        assert!((5.05..5.13).contains(&(at + onset(clip, at)?.unwrap())));
    }
    let encoded = |clip: &Clip| -> Result<Clip> {
        let out = export::render(&tools, clip, 1, &options, &Capabilities::default(), &job)?;
        let media = tools.probe(&out.path, &job.stop)?;
        assert_eq!(media.audio_tracks, 1);
        scan::manual(out.path, media, 0., clip.duration())
    };
    let cut = encoded(clip)?;
    assert!((5.05..5.13).contains(&(clip.start + onset(&cut, 0.)?.unwrap())));
    // Even a cut entirely before the first packet should preserve a silent track.
    let early = scan::manual(source, clip.media.clone(), 0., 2.)?;
    assert_eq!(onset(&encoded(&early)?, 0.)?, None);
    Ok(())
}

#[test]
fn cropping_keeps_delayed_video_in_sync_and_excludes_frames_after_the_cut() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let source = root.path().join("late picture.mp4");
    let job = Job::default();
    // The picture starts one second after the audio. A flash and a beep
    // coincide at 2s on the recording clock, 1s into the video stream.
    let mut cmd = tools.ff();
    cmd.args([
        "-itsoffset",
        "1",
        "-f",
        "lavfi",
        "-i",
        "color=blue:s=320x180:r=20:d=3,drawbox=color=white:t=fill:enable='between(t,1,1.48)'",
        "-f",
        "lavfi",
        "-i",
        "aevalsrc='if(between(t,2,2.5),0.35*sin(2*PI*440*t),0)':s=48000:d=4",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-g",
        "20",
        "-c:a",
        "aac",
        "-aac_coder",
        "twoloop",
        "-fps_mode",
        "passthrough",
    ]);
    job::run(cmd.arg(&source), &job.stop, 30)?;
    let media = tools.probe(&source, &job.stop)?;
    let options = Export {
        folder: root.path().join("exports"),
        format: Format::Square,
        framing: Framing::Action,
        hardware: Hardware::Cpu,
        ..Default::default()
    };
    for end in [1.8, 3.25] {
        let clip = scan::manual(source.clone(), media.clone(), 0.4, end)?;
        let output = export::render(&tools, &clip, 1, &options, &Default::default(), &job)?;
        let encoded = tools.probe(&output.path, &job.stop)?;
        let cut = scan::manual(output.path, encoded, 0., clip.duration())?;
        let mut flash = None;
        preview::video(&tools, &cut, 0., &job.stop, |frame| {
            let center = (frame.size[1] / 2 * frame.size[0] + frame.size[0] / 2) * 3;
            if flash.is_none() && frame.rgb[center] > 180 {
                flash = Some(frame.number as f64 / f64::from(preview::FPS));
            }
            Ok(())
        })?;
        let tone = preview_onset(&tools, &cut, 0, 0., &job.stop)?;
        if end < 2. {
            assert_eq!((flash, tone), (None, None), "included the later event");
        } else {
            let (flash, tone) = (flash.unwrap(), tone.unwrap());
            assert!((flash - 1.6).abs() < 0.06 && (tone - flash).abs() < 0.06);
        }
    }
    Ok(())
}

#[test]
fn sound_before_the_first_picture_survives_seeking_and_export() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let source = root.path().join("intro.mp4");
    let job = Job::default();
    let mut cmd = tools.ff();
    cmd.args([
        "-itsoffset",
        "1",
        "-f",
        "lavfi",
        "-i",
        "color=white:s=320x180:r=20:d=3",
        "-f",
        "lavfi",
        "-i",
        "aevalsrc='if(between(t,0.5,0.75),0.35*sin(2*PI*440*t),0)':s=48000:d=4",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-g",
        "20",
        "-c:a",
        "aac",
        "-aac_coder",
        "twoloop",
        "-fps_mode",
        "passthrough",
    ]);
    job::run(cmd.arg(&source), &job.stop, 30)?;
    let media = tools.probe(&source, &job.stop)?;
    let original = scan::manual(source.clone(), media.clone(), 0., 3.25)?;
    for known in [true, false] {
        let mut clip = original.clone();
        if !known {
            clip.media.video_start = None;
        }
        for at in [0., 0.4, 0.99] {
            assert!(matches!(
                preview::still(&tools, &clip, at, &job.stop)?,
                preview::Still::BeforePicture(first) if (first - 1.).abs() < 0.001
            ));
        }
        let preview::Still::Frame(frame) = preview::still(&tools, &clip, 1., &job.stop)? else {
            panic!("missing first picture");
        };
        assert_eq!(frame.size, [960, 540]);
        assert!(frame.rgb[0] > 180);
        assert_eq!(clip.media.video_start.is_some(), known);
    }
    assert!(tools.sheet(&source, &media, 0., 0.7, &job.stop).is_err());
    let jpeg = tools.sheet(&source, &media, 0.4, 3.4, &job.stop)?;
    let sheet = image::load_from_memory(&jpeg)?.into_luma8();
    for panel in 0..6 {
        let luma = sheet.get_pixel(208 + panel % 3 * 418, 117 + panel / 3 * 236)[0];
        assert_eq!(luma > 200, panel >= 2, "panel {panel}: {luma}");
    }
    for start in [0., 0.4] {
        let onset = preview_onset(&tools, &original, 0, start, &job.stop)?;
        assert!((0.48..0.52).contains(&(start + onset.expect("missing intro"))));
        let mut cmd = tools.audio(&source, &media, 0, start, 1.5);
        let raw = job::capture(cmd.args(["-f", "s16le", "pipe:1"]), &job.stop, 30, 60_000)?;
        assert_eq!(raw.len(), 48_000);
        let index = raw
            .chunks_exact(2)
            .position(|s| i16::from_le_bytes([s[0], s[1]]).unsigned_abs() > 3500)
            .expect("missing intro in scan");
        assert!((0.48..0.52).contains(&(start + index as f64 / 16_000.)));
    }
    let mut options = Export {
        folder: root.path().join("exports"),
        hardware: Hardware::Cpu,
        ..Default::default()
    };
    for (format, mute) in [
        (Format::Copy, false),
        (Format::H264, false),
        (Format::Square, true),
    ] {
        options.format = format;
        options.mute = mute;
        let mut clip = scan::manual(source.clone(), media.clone(), 0.4, 3.25)?;
        if !mute {
            // Recover picture timing with or without an exact stream count.
            clip.media.audio_tracks_known = format == Format::H264;
            clip.media.video_start = None;
            let onset = preview_onset(&tools, &clip, 0, 0.4, &job.stop)?.expect("intro omitted");
            assert!((0.08..0.12).contains(&onset));
        }
        let output = export::render(&tools, &clip, 1, &options, &Default::default(), &job)?;
        if !mute {
            assert!(clip.media.video_start.is_none());
        }
        let encoded = tools.probe(&output.path, &job.stop)?;
        let cut = scan::manual(output.path, encoded, 0., 2.6)?;
        if !mute {
            let onset = preview_onset(&tools, &cut, 0, 0., &job.stop)?.expect("intro omitted");
            assert!((0.06..0.14).contains(&onset), "{format:?}: {onset}");
        }
        if format != Format::Copy {
            assert!((output.duration - clip.duration()).abs() < 0.06);
        }
        let mut first_white = None;
        preview::video(&tools, &cut, 0., &job.stop, |frame| {
            if frame.rgb[0] > 180 && first_white.is_none() {
                first_white = Some(frame.number as f64 / f64::from(preview::FPS));
            }
            Ok(())
        })?;
        assert!((first_white.unwrap() - 0.6).abs() < 0.06, "{format:?}");
    }
    for end in [0.7, 1.] {
        assert!(original.check_range(0., end).is_err());
        let error = scan::manual(source.clone(), media.clone(), 0., end).unwrap_err();
        assert!(error.to_string().contains("first video frame"));
    }
    // Older saved ranges must remain readable, but may not be exported
    // after the missing first-frame timing is recovered.
    let mut imported = media;
    imported.video_start = None;
    let empty = scan::manual(source, imported, 0., 0.7)?;
    let error = export::render(&tools, &empty, 1, &options, &Default::default(), &job).unwrap_err();
    assert!(error.to_string().contains("first video frame"));
    assert_eq!(fs::read_dir(&options.folder)?.count(), 3);
    Ok(())
}

#[test]
fn a_delayed_44100_hz_mono_track_encodes_after_silence() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let source = root.path().join("delayed.mkv");
    let job = Job::default();
    // With FFmpeg 9.1 the default NMR encoder can stop making progress
    // at the change from silence to this 440 Hz tone at 192 kb/s.
    let mut cmd = tools.ff();
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "color=blue:s=320x180:r=24:d=3",
        "-itsoffset",
        "1",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=44100:duration=2",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-c:a",
        "pcm_s16le",
    ]);
    job::run(cmd.arg(&source), &job.stop, 30)?;
    let clip = scan::manual(source.clone(), tools.probe(&source, &job.stop)?, 0.25, 2.5)?;
    let options = Export {
        folder: root.path().join("encoded"),
        format: Format::H264,
        hardware: Hardware::Cpu,
        ..Default::default()
    };
    let out = export::render(&tools, &clip, 1, &options, &Default::default(), &job)?;
    let media = tools.probe(&out.path, &job.stop)?;
    assert_eq!(media.audio_tracks, 1);
    let cut = scan::manual(out.path, media, 0., 2.25)?;
    let onset = preview_onset(&tools, &cut, 0, 0., &job.stop)?.unwrap();
    assert!((0.72..=0.78).contains(&onset), "tone starts at {onset}");
    Ok(())
}

#[test]
fn a_late_second_track_cannot_be_dropped_or_replaced_by_the_first() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let job = Job::default();
    let source = root.path().join("two clocks.mp4");
    let mut cmd = tools.ff();
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "color=black:size=320x180:rate=12:duration=6",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=800:sample_rate=16000:duration=6",
        "-itsoffset",
        "3",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=300:sample_rate=48000:duration=3",
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-map",
        "2:a",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-preset",
        "ultrafast",
        "-g",
        "120",
        "-c:a",
        "aac",
    ]);
    job::run(cmd.arg(&source), &job.stop, 30)?;
    let info = tools.probe(&source, &job.stop)?;
    assert_eq!(info.audio_tracks, 2);
    let early = scan::manual(source.clone(), info.clone(), 0., 2.)?;
    let across = scan::manual(source, info, 1.25, 5.)?;
    let caps = Capabilities::default();
    let mut options = Export {
        folder: root.path().join("exports"),
        hardware: Hardware::Cpu,
        ..Default::default()
    };
    let render =
        |clip: &Clip, options: &Export| export::render(&tools, clip, 1, options, &caps, &job);
    // MP4 drops packetless tracks. Never publish an apparently successful
    // export that silently omitted the microphone or substituted other audio.
    for (track, counts) in [
        (None, "expected 2, found 1"),
        (Some(2), "expected 1, found 0"),
    ] {
        options.audio_track = track;
        let error = render(&early, &options).unwrap_err().to_string();
        assert!(
            error.contains(counts) && error.contains("precise cut"),
            "{error}"
        );
        assert_eq!(fs::read_dir(&options.folder)?.count(), 0);
    }
    // A lossless cut that includes both tracks can have a long keyframe lead-in.
    options.audio_track = None;
    let copied = render(&across, &options)?;
    assert!(copied.duration > across.duration() + 0.5);
    assert!(copied.warning.contains("Check the edges"));
    assert_eq!(
        copied.duration,
        tools.probe(&copied.path, &job.stop)?.duration
    );

    options.format = Format::H264;
    let encoded = |clip: &Clip, options: &Export| -> Result<Clip> {
        let out = render(clip, options)?;
        assert!(out.warning.is_empty());
        let media = tools.probe(&out.path, &job.stop)?;
        scan::manual(out.path, media, 0., clip.duration())
    };
    let onset = |clip: &Clip, track| preview_onset(&tools, clip, track, clip.start, &job.stop);
    for clip in [&across, &encoded(&across, &options)?] {
        assert_eq!(clip.media.audio_tracks, 2);
        assert!(onset(clip, 0)?.unwrap() < 0.03);
        assert!((1.70..1.80).contains(&onset(clip, 1)?.unwrap()));
    }
    options.audio_track = Some(2);
    let sole = encoded(&early, &options)?;
    assert_eq!(sole.media.audio_tracks, 1);
    assert_eq!(onset(&sole, 0)?, None);
    let sole = encoded(&across, &options)?;
    assert_eq!(sole.media.audio_tracks, 1);
    assert!((1.70..1.80).contains(&onset(&sole, 0)?.unwrap()));
    Ok(())
}

#[test]
fn contact_sheet_starts_at_the_requested_time_even_between_frames() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let source = root.path().join("steps.mp4");
    let stop = Default::default();
    let mut cmd = tools.ff();
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "color=black:s=320x180:r=10:d=14",
        "-vf",
        "drawbox=color=white:t=fill:enable='between(t,0,1)+between(t,9.5,11)'",
        "-threads",
        "2",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
    ]);
    job::run(cmd.arg(&source), &stop, 30)?;
    let media = tools.probe(&source, &stop)?;
    for offset in [0., 0.017, 0.45] {
        let bytes = tools.sheet(&source, &media, offset, 12. + offset, &stop)?;
        let sheet = image::load_from_memory(&bytes)?.into_luma8();
        assert_eq!(sheet.dimensions(), (1252, 470));
        for panel in 0..6 {
            let luma = sheet.get_pixel(208 + panel % 3 * 418, 117 + panel / 3 * 236)[0];
            assert_eq!(
                luma > 200,
                matches!(panel, 0 | 5),
                "panel {panel}, seek {offset}"
            );
        }
    }
    Ok(())
}

#[test]
fn cuts_keep_the_picture_orientation_but_drop_private_tags_and_chapters() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let mut clip = recording(&tools, root.path())?;
    let job = Job::default();
    let source = root.path().join("portrait.mp4");
    let metadata = root.path().join("chapter.txt");
    fs::write(
        &metadata,
        ";FFMETADATA1\ntitle=private-title\ncomment=private-comment\n\
         [CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=4000\ntitle=private-chapter\n",
    )?;
    let rotate = |matrix: bool| {
        let mut cmd = tools.ff();
        cmd.arg("-y");
        if matrix {
            cmd.args(["-display_rotation", "90"]);
        }
        cmd.arg("-i")
            .arg(&clip.source)
            .args(["-f", "ffmetadata", "-i"])
            .arg(&metadata);
        cmd.args([
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c",
            "copy",
            "-map_metadata",
            "1",
            "-map_chapters",
            "1",
            "-metadata:s:a:0",
            "handler_name=private-audio",
            "-metadata:s:v:0",
            "handler_name=private-video",
        ]);
        if !matrix {
            cmd.args(["-metadata:s:v:0", "rotate=90"]);
        }
        job::run(cmd.arg(&source), &job.stop, 30)
    };
    // Older FFmpeg versions set the display matrix via a rotate tag.
    rotate(true).or_else(|_| rotate(false))?;
    let tags = |path: &Path| -> Result<String> {
        let mut cmd = job::command(&tools.ffprobe);
        cmd.args([
            "-v",
            "error",
            "-of",
            "json",
            "-show_entries",
            "format_tags:stream_tags:chapter_tags:chapter=id",
            "-i",
        ])
        .arg(path);
        Ok(String::from_utf8(job::capture(
            &mut cmd, &job.stop, 30, 65536,
        )?)?)
    };
    let originals = tags(&source)?;
    for marker in [
        "private-title",
        "private-chapter",
        "private-audio",
        "private-video",
    ] {
        assert!(originals.contains(marker), "fixture missing {marker}");
    }
    clip.media = tools.probe(&source, &job.stop)?;
    clip.source = source;
    assert_eq!((clip.media.width, clip.media.height), (480, 270));
    assert_eq!(clip.media.oriented_size(), (270, 480));
    let check_frame = |path: &Path| -> Result<()> {
        let frame = image::load_from_memory(&tools.frame(path, 0.2, &job.stop)?)?;
        assert_eq!((frame.width(), frame.height()), (304, 540));
        Ok(())
    };
    check_frame(&clip.source)?;
    for format in [Format::Copy, Format::H264] {
        let options = Export {
            folder: root.path().join("exports"),
            format,
            hardware: Hardware::Cpu,
            ..Default::default()
        };
        let output = export::render(&tools, &clip, 1, &options, &Default::default(), &job)?;
        let properties = tools.probe(&output.path, &job.stop)?;
        assert_eq!(properties.oriented_size(), (270, 480));
        assert_eq!(properties.rotation_degrees != 0, format == Format::Copy);
        check_frame(&output.path)?;
        let result = tags(&output.path)?;
        assert!(!result.contains("private-"), "{format:?}: {result}");
        let info: serde_json::Value = serde_json::from_str(&result)?;
        assert!(info["chapters"].as_array().is_none_or(Vec::is_empty));
    }
    Ok(())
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
    let sheet = tools.sheet(&clip.source, &clip.media, clip.start, clip.end, &job.stop)?;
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

#[test]
fn export_preserves_only_the_requested_audio_and_never_substitutes_a_track() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let job = Job::default();
    let caps = Capabilities::default();
    let mut clip = recording(&tools, root.path())?;
    let multi = root.path().join("game and chat.mp4");
    let mut cmd = tools.ff();
    Tools::input(&mut cmd, &clip.source);
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=300:sample_rate=48000:duration=5",
        "-map",
        "0:v",
        "-map",
        "0:a",
        "-map",
        "1:a",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-ac",
        "2",
    ]);
    job::run(cmd.arg(&multi), &job.stop, 30)?;
    clip.media = tools.probe(&multi, &job.stop)?;
    clip.source = multi;
    assert_eq!(clip.media.audio_tracks, 2);
    let mut options = Export {
        folder: root.path().join("exports"),
        hardware: Hardware::Cpu,
        ..Default::default()
    };
    // Compare the actual tones in decoded stereo samples. A stream count
    // alone would also pass for an accidental downmix or the wrong stream.
    let check = |source: &Path, track: usize, tone: f32, excluded: f32| -> Result<()> {
        let media = tools.probe(source, &job.stop)?;
        let cut = scan::manual(source.to_owned(), media, 0.25, 0.75)?;
        let mut samples = Vec::new();
        preview::audio(&tools, &cut, track, cut.start, &job.stop, |packet| {
            samples.extend(packet);
            Ok(())
        })?;
        assert!(samples.len() > 40_000);
        for channel in 0..2 {
            let amplitude = |hz: f32| {
                let mut sin = 0.;
                let mut cos = 0.;
                for (i, frame) in samples.chunks_exact(2).enumerate() {
                    let phase = std::f32::consts::TAU * hz * i as f32 / preview::AUDIO_HZ as f32;
                    sin += frame[channel] * phase.sin();
                    cos += frame[channel] * phase.cos();
                }
                sin.hypot(cos) * 4. / samples.len() as f32
            };
            assert!(
                amplitude(tone) > 0.05,
                "missing {tone} Hz on channel {channel}"
            );
            assert!(
                amplitude(excluded) < 0.002,
                "leaked {excluded} Hz on channel {channel}"
            );
        }
        Ok(())
    };
    check(&clip.source, 1, 300., 800.)?;
    for format in [Format::Copy, Format::H264] {
        options.format = format;
        options.audio_track = None;
        let both = export::render(&tools, &clip, 1, &options, &caps, &job)?;
        assert_eq!(tools.probe(&both.path, &job.stop)?.audio_tracks, 2);
        check(&both.path, 0, 800., 300.)?;
        check(&both.path, 1, 300., 800.)?;
        options.audio_track = Some(2);
        let solo = export::render(&tools, &clip, 2, &options, &caps, &job)?;
        assert_eq!(tools.probe(&solo.path, &job.stop)?.audio_tracks, 1);
        check(&solo.path, 0, 300., 800.)?;
    }
    options.audio_track = Some(3);
    let error = export::render(&tools, &clip, 3, &options, &caps, &job).unwrap_err();
    assert!(error.to_string().contains("no audio track 3"));
    // Import the actual 0.9 shape: a nonzero file size and a presence flag.
    // There may be more streams. Probing cannot rewrite the imported review.
    let profile = Profile::isolated(root.path().join("native"));
    let library = root.path().join("library.json");
    let legacy = serde_json::json!({"schema":1,"scans":[{"files":[{
        "path":clip.source,
        "info":{"size_bytes":clip.media.size_bytes,"duration":clip.media.duration,"has_audio":true},
        "clips":[{"start":clip.start,"end":clip.end,"peak":clip.peak}]
    }]}]});
    fs::write(&library, legacy.to_string())?;
    assert_eq!(profile.import(&library, &job)?.imported, 1);
    let id = profile.list()?.scans.remove(0).id;
    let clip = profile.load(&id)?.clips.remove(0);
    assert!(clip.media.size_bytes > 0 && !clip.media.audio_tracks_known);
    let mut samples = 0;
    let mut decode = |track| {
        preview::audio(&tools, &clip, track, clip.start, &job.stop, |packet| {
            samples += packet.len();
            Ok(())
        })
    };
    assert!(decode(2).is_err());
    assert_eq!(samples, 0);
    preview::audio(&tools, &clip, 1, clip.start, &job.stop, |packet| {
        samples += packet.len();
        Ok(())
    })?;
    assert!(samples > 40_000);
    let error = export::render(&tools, &clip, 3, &options, &caps, &job).unwrap_err();
    assert!(error.to_string().contains("no audio track 3"));
    options.audio_track = Some(2);
    let imported = export::render(&tools, &clip, 4, &options, &caps, &job)?;
    check(&imported.path, 0, 300., 800.)?;
    options.mute = true;
    assert!(options.validate().is_err());
    options.mute = false;
    options.audio_track = None;
    let both = export::render(&tools, &clip, 5, &options, &caps, &job)?;
    assert_eq!(tools.probe(&both.path, &job.stop)?.audio_tracks, 2);
    assert_eq!(fs::read_dir(&options.folder)?.count(), 6);
    assert!(!profile.load(&id)?.clips[0].media.audio_tracks_known);
    Ok(())
}

#[test]
fn anamorphic_video_uses_display_aspect_for_review_and_resized_exports() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let source = root.path().join("wide.mp4");
    let job = Job::default();
    let mut cmd = tools.ff();
    // 720x576 with 64:45 pixels displays as 16:9. The middle gray region
    // is square on screen and should just fill a square center crop.
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "color=white:size=720x576:rate=24:duration=2",
        "-vf",
        "drawbox=x=156:y=0:w=408:h=576:color=gray:t=fill,setsar=64/45",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-threads",
        "2",
    ]);
    job::run(cmd.arg(&source), &job.stop, 30)?;
    let clip = scan::manual(source.clone(), tools.probe(&source, &job.stop)?, 0., 1.)?;
    let poster = image::load_from_memory(&tools.frame(&source, 0., &job.stop)?)?.into_luma8();
    assert_eq!(poster.dimensions(), (960, 540));
    preview::video(&tools, &clip, 0., &job.stop, |frame| {
        assert_eq!(frame.size, [960, 540]);
        Ok(())
    })?;
    let sheet = image::load_from_memory(&tools.sheet(&source, &clip.media, 0., 2., &job.stop)?)?
        .into_luma8();
    for panel in 0..6 {
        let y = 117 + panel / 3 * 236;
        let x = panel % 3 * 418;
        assert!(sheet.get_pixel(x + 20, y)[0] > 235);
        assert!(sheet.get_pixel(x + 208, y)[0].abs_diff(128) < 14);
    }
    for (format, framing, edge) in [
        (Format::Landscape, Framing::Fit, 255),
        (Format::Square, Framing::Action, 128),
    ] {
        let options = Export {
            format,
            framing,
            hardware: Hardware::Cpu,
            folder: root.path().join("cuts"),
            ..Default::default()
        };
        let out = export::render(&tools, &clip, 1, &options, &Default::default(), &job)?;
        let frame = image::load_from_memory(&tools.frame(&out.path, 0., &job.stop)?)?.into_luma8();
        let y = frame.height() / 2;
        for x in [frame.width() / 20, frame.width() * 19 / 20] {
            assert!(
                frame.get_pixel(x, y)[0].abs_diff(edge) < 14,
                "{format:?}, x={x}"
            );
        }
        assert!(frame.get_pixel(frame.width() / 2, y)[0].abs_diff(128) < 14);
    }
    Ok(())
}

#[test]
fn preview_framing_tracks_the_pixels_in_a_vertical_export() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let source = root.path().join("three-zones.mp4");
    let job = Job::default();
    let mut cmd = tools.ff();
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "color=black:s=640x360:r=24:d=4",
        "-vf",
        "drawbox=x=212:w=216:h=360:color=gray:t=fill,drawbox=x=428:w=212:h=360:color=white:t=fill",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-threads",
        "2",
    ]);
    job::run(cmd.arg(&source), &job.stop, 30)?;
    let mut clip = scan::manual(source.clone(), tools.probe(&source, &job.stop)?, 1., 3.)?;
    clip.focus_path = vec![[0., 0.18], [1., 0.5], [2., 0.82]];
    let options = Export {
        format: Format::Vertical,
        hardware: Hardware::Cpu,
        folder: root.path().join("cuts"),
        ..Default::default()
    };
    let out = export::render(&tools, &clip, 1, &options, &Default::default(), &job)?;
    let mut midpoints = vec![];
    for position in [0.1, 1., 1.9] {
        let frame =
            image::load_from_memory(&tools.frame(&out.path, position, &job.stop)?)?.into_luma8();
        let original =
            image::load_from_memory(&tools.frame(&source, position + clip.start, &job.stop)?)?
                .into_luma8();
        let [x0, _, x1, _] = export::preview_crop(&clip, &options, 16. / 9., position + clip.start);
        for (fraction, x) in [
            (0.25, frame.width() / 4),
            (0.5, frame.width() / 2),
            (0.75, frame.width() * 3 / 4),
        ] {
            let output_gray = frame.get_pixel(x, frame.height() / 2)[0];
            let u = (x0 + fraction * (x1 - x0)) * original.width() as f32;
            let expected = original.get_pixel(u as u32, original.height() / 2)[0];
            assert!(
                output_gray.abs_diff(expected) <= 12,
                "at {position}, {fraction}: output {output_gray}, preview {expected}"
            );
        }
        midpoints.push(frame.get_pixel(frame.width() / 2, frame.height() / 2)[0]);
    }
    assert!(midpoints[0] < 12 && (112..=144).contains(&midpoints[1]) && midpoints[2] > 240);
    // The camera path keeps its original time base when start is moved in
    // either direction. Compare real trimmed pixels at the same source time.
    for start in [1.75, 0.5] {
        clip.set_range(start, 2.875)?;
        let saved = export::render(&tools, &clip, 2, &options, &Default::default(), &job)?;
        for (at, expected) in [(2., 128u8), (2.75, 255)] {
            let frame =
                image::load_from_memory(&tools.frame(&saved.path, at - start, &job.stop)?)?
                    .into_luma8();
            let actual = frame.get_pixel(frame.width() / 2, frame.height() / 2)[0];
            assert!(
                actual.abs_diff(expected) <= 12,
                "trim start={start} at={at}: {actual}"
            );
            let [left, _, right, _] = export::preview_crop(&clip, &options, 16. / 9., at);
            let focus = (left + right) * 0.5;
            assert!((focus - if at == 2. { 0.5 } else { 0.74 }).abs() < 0.001);
        }
    }
    Ok(())
}

#[test]
fn a_rescan_recovers_an_edited_range_only_for_the_same_recording_and_peak() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let profile = Profile::isolated(root.path().join("profile"));
    let job = Job::default();
    let original = recording(&tools, root.path())?;
    let mut edited = original.clone();
    edited.set_range(1.7, 2.)?;
    edited.note = "tighter edit".into();
    let mut saved = Scan {
        clips: vec![edited.clone()],
        ..Default::default()
    };
    profile.save(&mut saved)?;
    for (peak, changed, restored) in [
        (1.8, false, true),
        (1.9, false, false),
        (2.25, false, false),
        (1.8, true, false),
    ] {
        let mut next = original.clone();
        next.peak = peak;
        if changed {
            next.media.modified_ms += 20;
        }
        let mut scan = Scan {
            clips: vec![next],
            ..Default::default()
        };
        profile.inherit(&mut scan, &job)?;
        assert_eq!(scan.clips[0].note == "tighter edit", restored);
        assert_eq!(scan.clips[0].original_range.is_some(), restored);
        if restored {
            assert_eq!(scan.clips[0].range(), edited.range());
            let options = Export {
                folder: root.path().join("out"),
                format: Format::H264,
                hardware: Hardware::Cpu,
                subtitles: true,
                ..Default::default()
            };
            let result = export::render(
                &tools,
                &scan.clips[0],
                1,
                &options,
                &Default::default(),
                &job,
            )?;
            let srt = fs::read_to_string(result.subtitles.unwrap())?;
            assert!(srt.contains("00:00:00,000 --> 00:00:00,300"));
        }
    }
    Ok(())
}

#[test]
fn failed_clip_does_not_lose_other_files_or_override_concurrent_edits() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let profile = Profile::isolated(root.path().join("profile"));
    let clip = recording(&tools, root.path())?;
    let mut scan = Scan {
        clips: vec![clip; 3],
        ..Default::default()
    };
    scan.clips[1].source = root.path().join("missing.mp4");
    profile.save(&mut scan)?;
    let options = Export {
        folder: root.path().join("cuts"),
        ..Default::default()
    };
    let job = Job::default();
    let report = export::batch(&tools, &profile, &mut scan, &[0, 1, 2], &options, &job)?;
    assert_eq!(report.errors.len(), 1);
    assert!(report.errors[0].contains("Clip 2 (missing.mp4)"));
    assert_eq!(report.outputs.len(), 2);
    assert!(!report.cancelled && report.history_error.is_none());
    let mut newer = profile.load(&scan.id)?;
    assert!(newer.clips[1].exports.is_empty());
    for (index, output) in [0, 2].into_iter().zip(report.outputs) {
        assert!(output.path.is_file());
        assert_eq!(newer.clips[index].exports, [output.path]);
    }
    newer.clips[0].note = "Edited in another window".into();
    profile.save(&mut newer)?;
    let report = export::batch(&tools, &profile, &mut scan, &[0, 2], &options, &job)?;
    assert_eq!(report.outputs.len(), 2);
    assert!(report.errors.is_empty());
    assert_eq!(report.warnings.len(), 1);
    assert!(report.history_error.unwrap().contains("another window"));
    assert_eq!(scan.clips[0].exports.len(), 2);
    assert_eq!(scan.clips[2].exports.len(), 2);
    assert_eq!(fs::read_dir(options.folder)?.count(), 4);
    let preserved = profile.load(&scan.id)?;
    assert_eq!(preserved.clips[0].note, newer.clips[0].note);
    assert_eq!(preserved.clips[0].exports.len(), 1);
    Ok(())
}

#[test]
fn cancelling_during_an_encode_removes_staging_and_preserves_finished_cuts() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let profile = Profile::isolated(root.path().join("profile"));
    let clip = recording(&tools, root.path())?;
    // Extend the fixture cheaply with stream copy. A short input may already
    // have finished when FFmpeg first reports a nonzero timestamp.
    let source = root.path().join("long.mkv");
    let mut cmd = tools.ff();
    cmd.args(["-stream_loop", "36", "-i"])
        .arg(&clip.source)
        .args(["-c", "copy"])
        .arg(&source);
    job::run(&mut cmd, &Stop::default(), 30)?;
    let long = scan::manual(
        source.clone(),
        tools.probe(&source, &Stop::default())?,
        0.,
        180.,
    )?;
    let mut scan = Scan {
        clips: vec![clip, long],
        ..Default::default()
    };
    profile.save(&mut scan)?;
    let options = Export {
        folder: root.path().join("clips"),
        format: Format::Vertical,
        hardware: Hardware::Cpu,
        ..Default::default()
    };
    let cancel = Stop::default();
    // The second encoder has to emit output time before we cancel. A stop
    // between files would leave the cleanup of a live staging file untested.
    let job = Job::new(cancel.clone(), move |p, text| {
        if (0.53..0.95).contains(&p) && text.starts_with("Exporting ") {
            cancel.cancel();
        }
    });
    let report = export::batch(&tools, &profile, &mut scan, &[0, 1], &options, &job)?;
    assert!(report.cancelled && report.errors.is_empty());
    assert_eq!(report.outputs.len(), 1);
    assert_eq!(fs::read_dir(options.folder)?.count(), 1);
    let saved = profile.load(&scan.id)?;
    assert_eq!(saved.clips[0].exports, [report.outputs[0].path.clone()]);
    assert!(saved.clips[1].exports.is_empty());
    assert_eq!(
        tools
            .probe(&report.outputs[0].path, &Stop::default())?
            .audio_tracks,
        1
    );
    Ok(())
}

#[test]
fn stopping_a_live_scan_does_not_add_a_partial_library_record() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let profile = Profile::isolated(root.path().join("profile"));
    let path = root.path().join("long.mp4");
    let mut cmd = tools.ff();
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=224x128:rate=6:duration=90",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-preset",
        "ultrafast",
    ]);
    job::run(cmd.arg(&path), &Default::default(), 30)?;
    let cancel = Stop::default();
    let motion = std::sync::atomic::AtomicUsize::new(0);
    let job = Job::new(cancel.clone(), move |_, text| {
        if text == "Measuring motion"
            && motion.fetch_add(1, std::sync::atomic::Ordering::Relaxed) > 0
        {
            cancel.cancel();
        }
    });
    let request = Request {
        inputs: vec![path.clone()],
        exclude: root.path().join("exports"),
        settings: Detection::default(),
    };
    let result = request.run(&profile, &tools, &job);
    assert_eq!(result.unwrap_err().to_string(), "Cancelled");
    assert!(profile.list()?.scans.is_empty());
    assert!(tools.probe(&path, &Stop::default())?.duration >= 89.);
    Ok(())
}

#[test]
fn real_peaks_reopen_rescan_and_export_only_kept_clips() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let profile = Profile::isolated(root.path().join("profile"));
    let source = root.path().join("Quiet then loud.mp4");
    let mut cmd = tools.ff();
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "color=black:size=320x180:rate=12:duration=18",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=500:sample_rate=32000:duration=18",
        "-af",
        // Equal-volume plateaus do not have a unique peak. Different AAC
        // encoders can put their loudest packet anywhere within the plateau.
        // Center each burst on a single half-second measurement bin instead.
        "volume=0:enable='not(between(t,3.05,3.45)+between(t,12.05,12.45))'",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-preset",
        "ultrafast",
        "-g",
        "12",
        "-c:a",
        "aac",
    ]);
    let job = Job::default();
    job::run(cmd.arg(&source), &job.stop, 30)?;
    fs::write(root.path().join("unfinished.webm"), "not a video")?;
    let output = Export {
        folder: root.path().join("clips"),
        format: Format::H264,
        hardware: Hardware::Cpu,
        ..Default::default()
    };
    let options = Detection {
        before: 1.5,
        after: 1.5,
        recursive: true,
        ..Default::default()
    };
    let run = || {
        scan::scan(
            &tools,
            &profile,
            &[root.path().to_owned()],
            &output.folder,
            &options,
            &job,
        )
    };
    let mut original = run()?;
    assert_eq!(original.files, 2);
    assert_eq!(original.errors.len(), 1);
    assert!(original.errors[0].contains("unfinished.webm"));
    assert_eq!(original.clips.len(), 2);
    for (clip, expected) in original.clips.iter().zip([3.25, 12.25]) {
        assert!(
            (clip.peak - expected).abs() < 0.25,
            "peak at {}, expected {expected}",
            clip.peak
        );
        assert_eq!(clip.reason, "Audio peak");
    }
    assert!(!profile.root.exists());
    original.clips[0].keep = false;
    original.clips[1].tags = "finish".into();
    profile.save(&mut original)?;
    let report = export::batch(&tools, &profile, &mut original, &[1], &output, &job)?;
    assert!(report.errors.is_empty());
    assert_eq!(report.outputs.len(), 1);
    let reloaded = profile.load(&original.id)?;
    assert_eq!(reloaded.kept(), 1);
    assert_eq!(reloaded.clips[1].exports, [report.outputs[0].path.clone()]);
    let mut again = run()?;
    assert_eq!(
        again.files, 2,
        "must exclude previous exports from discovery"
    );
    profile.inherit(&mut again, &job)?;
    assert_eq!(again.kept(), 1);
    assert!(again.clips[1].matches("finish"));
    assert_eq!(again.clips[1].exports, reloaded.clips[1].exports);
    Ok(())
}

/// Real HTTP on an ephemeral loopback port. Only the model's response is
/// scripted. No remote endpoint, model download or external service needed.
fn serve_review(listener: TcpListener, response: &str) -> Result<()> {
    listener.set_nonblocking(true)?;
    let start = Instant::now();
    let mut stream = loop {
        match listener.accept() {
            Ok((socket, _)) => break socket,
            Err(e)
                if e.kind() == std::io::ErrorKind::WouldBlock
                    && start.elapsed() < Duration::from_secs(15) =>
            {
                thread::sleep(Duration::from_millis(10));
            }
            Err(e) => return Err(e.into()),
        }
    };
    stream.set_nonblocking(false)?;
    stream.set_read_timeout(Some(Duration::from_secs(5)))?;
    let mut reader = BufReader::new(&mut stream);
    let mut header = String::new();
    reader.read_line(&mut header)?;
    assert!(header.starts_with("POST /v1/chat/completions HTTP/"));
    let mut length = 0;
    loop {
        header.clear();
        if reader.read_line(&mut header)? == 0 || header.trim().is_empty() {
            break;
        }
        if let Some(n) = header.to_lowercase().strip_prefix("content-length:") {
            length = n.trim().parse::<usize>()?;
        }
    }
    assert!((100..2_000_000).contains(&length));
    let mut body = vec![0; length];
    reader.read_exact(&mut body)?;
    let payload: serde_json::Value = serde_json::from_slice(&body)?;
    assert_eq!(payload["model"], "local-test");
    let image = &payload["messages"][0]["content"][0]["image_url"]["url"];
    assert!(
        image
            .as_str()
            .unwrap()
            .starts_with("data:image/jpeg;base64,")
    );
    assert!(!payload.to_string().contains("Round 1 - test"));
    let answer = serde_json::json!({"choices":[{"message":{"content":response}}]}).to_string();
    write!(
        stream,
        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{answer}",
        answer.len()
    )?;
    Ok(())
}

#[test]
fn server_scan_requires_a_valid_response_and_concrete_event_evidence() -> Result<()> {
    let Some(tools) = ffmpeg() else { return Ok(()) };
    let root = tempfile::tempdir()?;
    let profile = Profile::isolated(root.path().join("profile"));
    let clip = recording(&tools, root.path())?;
    for (response, expected) in [
        (
            r#"{"kind":"round_win","frame":4,"confidence":98,"evidence":"ROUND WON"}"#,
            Some(1),
        ),
        (
            r#"{"kind":"round_win","frame":4,"confidence":100,"evidence":"REPLAY"}"#,
            Some(0),
        ),
        ("I don't know", None),
    ] {
        let listener = TcpListener::bind(("127.0.0.1", 0))?;
        let settings = Detection {
            mode: Mode::Server,
            server: format!("http://{}/v1", listener.local_addr()?),
            server_model: "local-test".into(),
            game_guard: false,
            ..Default::default()
        };
        let server = thread::spawn(move || serve_review(listener, response));
        let result = scan::scan(
            &tools,
            &profile,
            std::slice::from_ref(&clip.source),
            Path::new(""),
            &settings,
            &Job::default(),
        );
        server.join().unwrap()?;
        if let Some(expected) = expected {
            let scan = result?;
            assert_eq!(scan.clips.len(), expected);
            assert_eq!(scan.backend, "Local server / local-test");
            if expected == 1 {
                let cut = &scan.clips[0];
                assert_eq!(cut.reason, "Round won");
                assert!((cut.peak - 2.5).abs() < 0.01);
            }
        } else {
            assert!(
                result
                    .unwrap_err()
                    .to_string()
                    .contains("No AI review succeeded")
            );
        }
    }
    Ok(())
}
