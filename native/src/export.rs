//! Render into an owned sibling then publish without overwriting any existing
//! name. An encoder can fail after a successful probe (busy driver, bad size).
use crate::hardware::{Capabilities, Codec, encode_args};
use crate::job::{self, Job};
use crate::media::{AUDIO_SYNC, Tools, check_source, fit_picture, picture_intro, seconds, seek};
use crate::model::{Clip, Export, Format, Framing, Hardware, Scan, clock, label};
use crate::storage::Profile;
use anyhow::{Context, Result, bail, ensure};
use serde::{Deserialize, Serialize};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;
use tempfile::{Builder, TempPath};

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Output {
    pub path: PathBuf,
    pub encoder: String,
    /// Measured container duration, which can exceed the selected range
    /// when stream copy starts at an earlier keyframe.
    pub duration: f64,
    pub warning: String,
    pub subtitles: Option<PathBuf>,
}

#[derive(Default, Debug, Serialize)]
pub struct Batch {
    pub outputs: Vec<Output>,
    pub errors: Vec<String>,
    pub warnings: Vec<String>,
    pub cancelled: bool,
    /// Completed files still exist if a concurrent edit prevented a save.
    /// The desktop keeps its in-memory copy available for recovery.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub history_error: Option<String>,
}

/// Publish one file at a time. Completed files and review history survive a
/// later encoder failure or cancellation. Never publish the staging file.
pub fn batch(
    tools: &Tools,
    profile: &Profile,
    scan: &mut Scan,
    indices: &[usize],
    options: &Export,
    job: &Job,
) -> Result<Batch> {
    ensure!(!indices.is_empty(), "Keep at least one clip to export");
    options.validate()?;
    ensure!(
        indices.iter().all(|&i| i < scan.clips.len()),
        "The clip selection changed. Select the clips again."
    );
    let mut report = Batch::default();
    let caps = match options.capabilities(tools, &job.part(0., 0.05)) {
        Ok(caps) => caps,
        Err(e) => {
            job.check()?;
            report
                .warnings
                .push(format!("Could not test GPU encoders. Using CPU. {e:#}"));
            Capabilities::default()
        }
    };
    for (i, &index) in indices.iter().enumerate() {
        if job.stop.cancelled() {
            report.cancelled = true;
            break;
        }
        let part = job.part(0.05, 1.).item(i, indices.len());
        let clip = &mut scan.clips[index];
        match render(tools, clip, index + 1, options, &caps, &part) {
            Ok(output) => {
                clip.exports.push(output.path.clone());
                if !output.warning.is_empty() && !report.warnings.contains(&output.warning) {
                    report.warnings.push(output.warning.clone());
                }
                report.outputs.push(output);
                if report.history_error.is_none()
                    && let Err(e) = profile.save(scan)
                {
                    report.warnings.push(format!(
                        "Video saved, but could not update the library. {e:#}"
                    ));
                    report.history_error = Some(format!("{e:#}"));
                }
            }
            Err(_) if job.stop.cancelled() => {
                report.cancelled = true;
                break;
            }
            Err(e) => report.errors.push(format!(
                "Clip {} ({}): {e:#}",
                index + 1,
                label(&clip.source)
            )),
        }
    }
    Ok(report)
}

impl Export {
    pub fn codec(&self) -> Codec {
        if matches!(self.format, Format::Hevc | Format::VerticalHevc) {
            Codec::Hevc
        } else {
            Codec::H264
        }
    }

    pub fn validate(&self) -> Result<()> {
        ensure!(
            !self.folder.as_os_str().is_empty(),
            "Choose an export folder"
        );
        ensure!(
            (12..=36).contains(&self.quality),
            "Choose a quality between 12 and 36"
        );
        ensure!(
            !self.subtitles || self.format != Format::Copy,
            "Subtitle timing needs a precise cut. Choose H.264, HEVC or a resized format."
        );
        ensure!(
            self.audio_track
                .is_none_or(|n| (1..=32).contains(&n) && !self.mute),
            "Choose all audio, one track from 1 to 32, or no audio"
        );
        ensure!(
            self.template.chars().count() <= 256,
            "Shorten the filename template to 256 characters"
        );
        Ok(())
    }

    /// Never substitute another track: it could contain a private conversation.
    /// Unknown counts are checked again against the source before rendering.
    pub fn check_audio(&self, clip: &Clip) -> Result<()> {
        if let Some(n) = self.audio_track {
            ensure!(
                n > 0 && clip.media.can_select_audio(usize::from(n - 1)),
                "{} has no audio track {n}. Choose another track or remove audio.",
                label(&clip.source)
            );
        }
        Ok(())
    }

    pub fn capabilities(&self, tools: &Tools, job: &Job) -> Result<Capabilities> {
        self.validate()?;
        if self.format == Format::Copy || self.hardware == Hardware::Cpu {
            Ok(Capabilities::default())
        } else {
            Capabilities::probe(tools, job)
        }
    }
}

pub fn filename(clip: &Clip, index: usize, options: &Export) -> Result<String> {
    ensure!(
        options.template.chars().count() <= 256,
        "Shorten the filename template to 256 characters"
    );
    let mut text = String::new();
    let mut rest = options.template.trim();
    while let Some((literal, after)) = rest.split_once('{') {
        ensure!(
            !literal.contains('}'),
            "Unmatched bracket in the filename template"
        );
        text.push_str(literal);
        let (token, remainder) = after
            .split_once('}')
            .context("Missing closing bracket in the filename template")?;
        text.push_str(&match token {
            "source" => clip
                .source
                .file_stem()
                .unwrap_or_default()
                .to_string_lossy()
                .into_owned(),
            "index" | "index:02d" => format!("{index:02}"),
            "start" => clock(clip.start).replace(':', "-"),
            "end" => clock(clip.end).replace(':', "-"),
            "peak" => clock(clip.peak).replace(':', "-"),
            "duration" => clock(clip.duration()).replace(':', "-"),
            "date" => time::OffsetDateTime::now_utc().date().to_string(),
            "game" => clip
                .source
                .parent()
                .and_then(Path::file_name)
                .map_or_else(|| "game".into(), |s| s.to_string_lossy().into_owned()),
            "score" => clip.score.to_string(),
            "tag" => clip
                .tags
                .split(',')
                .next()
                .unwrap_or_default()
                .trim()
                .to_owned(),
            "preset" => options.format.label().to_string(),
            _ => bail!("Unknown filename field: {{{token}}}"),
        });
        rest = remainder;
    }
    ensure!(
        !rest.contains('}'),
        "Unmatched bracket in the filename template"
    );
    text.push_str(rest);
    if let Some((stem, ext)) = text.rsplit_once('.')
        && crate::media::EXTENSIONS
            .iter()
            .any(|e| e.eq_ignore_ascii_case(ext))
        && !stem.is_empty()
    {
        text.truncate(stem.len());
    }
    let mut limit = 0;
    let mut safe: String = text
        .chars()
        .take_while(|c| {
            limit += c.len_utf16();
            limit <= 130
        })
        .map(|c| {
            if c.is_control() || "\\/:*?\"<>|".contains(c) {
                '_'
            } else {
                c
            }
        })
        .collect();
    safe = safe.trim_matches([' ', '.']).to_owned();
    ensure!(
        !safe.is_empty(),
        "Enter a filename template, such as {{source}}_{{index}}"
    );
    let first = safe
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end()
        .to_uppercase();
    if matches!(
        first.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) || (first.starts_with("COM") || first.starts_with("LPT"))
        && first.len() == 4
        && first.ends_with(|c: char| c.is_ascii_digit())
    {
        safe.insert(0, '_');
    }
    let ext = if options.format == Format::Copy {
        clip.source
            .extension()
            .and_then(|s| s.to_str())
            .unwrap_or("mkv")
            .to_ascii_lowercase()
    } else {
        "mp4".to_string()
    };
    ensure!(
        crate::media::EXTENSIONS.contains(&ext.as_str()),
        "Unsupported source type"
    );
    Ok(format!("{safe}.{ext}"))
}

fn publish(mut temp: TempPath, target: &Path) -> Result<PathBuf> {
    let stem = target
        .file_stem()
        .context("Missing output name")?
        .to_string_lossy();
    let ext = target
        .extension()
        .context("Missing output type")?
        .to_string_lossy();
    for i in 1..=10_000 {
        let name = if i == 1 {
            target.to_owned()
        } else {
            target.with_file_name(format!("{stem}_{i}.{ext}"))
        };
        match temp.persist_noclobber(&name) {
            Ok(()) => return Ok(name),
            Err(e) if e.error.kind() == std::io::ErrorKind::AlreadyExists => temp = e.path,
            Err(e) => return Err(e.error).context("Could not save the export"),
        }
    }
    bail!("Too many files with the same name. Change the filename template.")
}

// Both the live framing preview and the FFmpeg filter use this bounded path.
// Reject a malformed path as a whole so a partially valid sequence cannot
// produce momentary camera jumps or non-finite filter arguments.
fn camera(clip: &Clip, framing: Framing) -> (f32, &[[f32; 2]]) {
    let fixed = match framing {
        Framing::Left => 0.2,
        Framing::Right => 0.8,
        Framing::Action if clip.focus_x > 0. => clip.focus_x.clamp(0.05, 0.95),
        _ => 0.5,
    };
    let path = &clip.focus_path;
    let original = clip.original();
    if framing == Framing::Action
        && (2..=17).contains(&path.len())
        && path.iter().all(|&[t, x]| {
            t.is_finite()
                && t >= 0.
                && t <= (original.end - original.start) as f32 + 0.01
                && (0.0..=1.).contains(&x)
        })
        && path.windows(2).all(|pair| pair[1][0] - pair[0][0] >= 0.001)
    {
        return (path[path.len() - 1][1], path);
    }
    (fixed, &[])
}

fn focus_expr(clip: &Clip, framing: Framing) -> String {
    let (last, path) = camera(clip, framing);
    let offset = clip.start - clip.original().start;
    let time = if offset == 0. {
        "t".into()
    } else {
        format!("(t{offset:+.6})")
    };
    let mut expr = format!("{last:.4}");
    for pair in path.windows(2).rev() {
        let [a, x] = pair[0];
        let [b, y] = pair[1];
        let slope = (y - x) / (b - a);
        expr = format!("if(lt({time},{b:.3}),{x:.4}+{slope:.8}*max(0,{time}-{a:.3}),{expr})");
    }
    expr
}

/// Normalized left, top, right, bottom of the picture included in the output.
/// Use the displayed aspect after autorotation. The renderer works from a
/// scaled preview, so final even-pixel crop rounding can differ slightly.
pub fn preview_crop(clip: &Clip, options: &Export, aspect: f32, at: f64) -> [f32; 4] {
    const FULL: [f32; 4] = [0., 0., 1., 1.];
    let Some((w, h)) = options.format.dimensions() else {
        return FULL;
    };
    if options.framing == Framing::Fit || !aspect.is_finite() || aspect <= 0. {
        return FULL;
    }
    let (last, path) = camera(clip, options.framing);
    let t = (at - clip.original().start) as f32;
    let focus = path
        .windows(2)
        .find_map(|pair| {
            let [a, x] = pair[0];
            let [b, y] = pair[1];
            (t < b).then(|| x + (y - x) * (t - a).max(0.) / (b - a))
        })
        .unwrap_or(last);
    let output_aspect = w as f32 / h as f32;
    let width = (output_aspect / aspect).min(1.);
    let height = (aspect / output_aspect).min(1.);
    let left = (focus - width * 0.5).clamp(0., 1. - width);
    let top = (1. - height) * 0.5;
    [left, top, left + width, top + height]
}

pub fn video_filter(clip: &Clip, options: &Export) -> String {
    let Some((w, h)) = options.format.dimensions() else {
        return "pad=ceil(iw/2)*2:ceil(ih/2)*2".into();
    };
    if options.framing == Framing::Fit {
        return format!(
            "{},pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black",
            fit_picture(w, h)
        );
    }
    // Crop in coded pixels, accounting for how wide each pixel is when
    // displayed. Scaling the crop to the output then makes pixels square.
    // The input clock and any black intro already make t relative to the cut.
    // Resetting timestamps here could include pictures after the selected end.
    let focus = focus_expr(clip, options.framing);
    format!(
        "crop=w='max(2,trunc(min(iw,ih*{w}/{h}/sar)/2)*2)':h='max(2,trunc(min(ih,iw*{h}/{w}*sar)/2)*2)':x='clip(iw*({focus})-ow/2,0,iw-ow)':y='(ih-oh)/2',scale={w}:{h}:flags=bicubic,setsar=1"
    )
}

fn attempt(
    tools: &Tools,
    clip: &Clip,
    options: &Export,
    hw: Hardware,
    path: &Path,
    job: &Job,
) -> Result<(TempPath, String, f64)> {
    let ext = path
        .extension()
        .context("Missing file extension")?
        .to_string_lossy();
    let temp = Builder::new()
        .prefix(".clipper-")
        .suffix(&format!(".{ext}"))
        .tempfile_in(path.parent().context("Choose an output folder")?)?
        .into_temp_path();
    let mut cmd = tools.ff();
    cmd.args(["-y", "-progress", "pipe:1", "-threads", "4"]);
    let extra = seek(&mut cmd, &clip.media, clip.start);
    Tools::input(&mut cmd, &clip.source);
    cmd.args([
        "-t",
        &seconds(clip.duration()),
        "-map",
        "0:V:0",
        "-map_metadata",
        "-1",
        "-map_metadata:s",
        "-1",
        "-map_chapters",
        "-1",
    ]);
    if options.mute {
        cmd.arg("-an");
    } else if let Some(number) = options.audio_track {
        cmd.args(["-map", &format!("0:a:{}", number - 1)]);
    } else {
        cmd.args(["-map", "0:a?"]);
    }
    let encoder = if options.format == Format::Copy {
        cmd.args(["-c", "copy", "-avoid_negative_ts", "make_zero"]);
        if extra > 0. {
            // Discard earlier audio, but keep the first keyframe even if
            // its decode timestamp falls just before the presentation time.
            cmd.args(["-copypriorss:v", "1", "-copypriorss:a", "0"]);
        }
        "copy"
    } else {
        let codec = options.codec();
        let intro = picture_intro(&clip.media, clip.start);
        cmd.args(["-vf", &format!("{intro}{}", video_filter(clip, options))]);
        encode_args(&mut cmd, codec, hw, options.quality);
        if codec == Codec::Hevc {
            cmd.args(["-tag:v", "hvc1"]);
        }
        if !options.mute && clip.media.audio_tracks > 0 {
            // With the pinned FFmpeg 9.1 build, NMR stalled on delayed
            // 44.1 kHz mono and twoloop on a tone before the first picture.
            // Fast completed both timing fixtures.
            cmd.args([
                "-af",
                AUDIO_SYNC,
                "-c:a",
                "aac",
                "-aac_coder",
                "fast",
                "-b:a",
                "192k",
            ]);
        }
        cmd.args(["-movflags", "+faststart"]);
        codec.name(hw)
    };
    cmd.arg(&temp);
    let status = format!("Exporting {} ({encoder})", label(path));
    job.progress(0., &status);
    let timeout = Duration::from_secs((clip.duration() as u64 * 40).max(180));
    job::stream(&mut cmd, &job.stop, timeout, |reader| {
        for line in BufReader::new(reader).lines() {
            if let Some(us) = line?
                .strip_prefix("out_time_us=")
                .and_then(|t| t.parse::<f64>().ok())
            {
                job.progress(
                    (us / 1_000_000. / clip.duration()).clamp(0., 0.99) as f32,
                    &status,
                );
            }
        }
        Ok(())
    })?;
    ensure!(
        fs::metadata(&temp)?.len() > 0,
        "FFmpeg returned an empty file"
    );
    let verified = tools.probe(&temp, &job.stop)?;
    let expected = if options.mute {
        0
    } else if options.audio_track.is_some() {
        1
    } else {
        clip.media.audio_tracks
    };
    ensure!(
        verified.audio_tracks == expected,
        "Audio tracks in the cut: expected {expected}, found {}. Check whether the selected tracks cover this time. Try a precise cut or choose No audio.",
        verified.audio_tracks
    );
    if let Some((w, h)) = options.format.dimensions() {
        ensure!(
            (verified.width, verified.height) == (w, h),
            "The output frame size is incorrect"
        );
    }
    if options.format != Format::Copy {
        ensure!(
            (verified.duration - clip.duration()).abs() < 0.6,
            "The exported duration is incorrect. Check the source file."
        );
    }
    Ok((temp, encoder.into(), verified.duration))
}

pub fn render(
    tools: &Tools,
    clip: &Clip,
    index: usize,
    options: &Export,
    caps: &Capabilities,
    job: &Job,
) -> Result<Output> {
    job.check()?;
    clip.validate()?;
    check_source(&clip.source, &clip.media)?;
    options.validate()?;
    // Recover missing timing and stream counts without rewriting old reviews.
    let mut probed;
    let clip = if clip.media.needs_probe() {
        probed = clip.clone();
        probed.media = tools.probe(&clip.source, &job.stop)?;
        probed.validate()?;
        &probed
    } else {
        clip
    };
    options.check_audio(clip)?;
    clip.media.check_video_end(clip.end)?;
    let name = filename(clip, index, options)?;
    fs::create_dir_all(&options.folder).context("Could not create the export folder")?;
    let path = options.folder.canonicalize()?.join(name);
    let codec = options.codec();
    let hw = if options.format == Format::Copy {
        Hardware::Cpu
    } else {
        caps.choose(codec, options.hardware)
    };
    let mut warning = String::new();
    if options.format != Format::Copy
        && options.hardware != Hardware::Auto
        && options.hardware != hw
    {
        warning = format!(
            "{} was unavailable for this codec. Used CPU.",
            options.hardware.label()
        );
    }
    let (temp, encoder, duration) = match attempt(tools, clip, options, hw, &path, job) {
        Err(err) if hw != Hardware::Cpu => {
            job.check()?;
            warning = format!("{} export failed. Used CPU. {err}", hw.label());
            attempt(tools, clip, options, Hardware::Cpu, &path, job)
                .with_context(|| format!("{} and CPU export both failed: {err}", hw.label()))?
        }
        result => result?,
    };
    job.check()?;
    check_source(&clip.source, &clip.media)?;
    let path = publish(temp, &path)?;
    if options.format == Format::Copy && (duration - clip.duration()).abs() > 0.5 {
        warning = format!(
            "{}: lossless cut is {duration:.2} s for a {:.2} s selection. Check the edges before sharing. Choose H.264 or HEVC for precise timing.",
            label(&path),
            clip.duration()
        );
    }
    let mut subtitles = None;
    if options.subtitles {
        let result = write_srt(clip, &path);
        match result {
            Ok(file) => subtitles = Some(file),
            Err(e) => {
                warning = format!("{warning} Video saved. No subtitle file: {e}")
                    .trim()
                    .to_string();
            }
        }
    }
    job.progress(1., &format!("Saved {}", label(&path)));
    Ok(Output {
        path,
        encoder,
        duration,
        warning,
        subtitles,
    })
}

fn srt_time(time: f64) -> String {
    let ms = (time.max(0.) * 1000.).round() as u64;
    format!(
        "{:02}:{:02}:{:02},{:03}",
        ms / 3_600_000,
        (ms / 60_000) % 60,
        (ms / 1000) % 60,
        ms % 1000
    )
}

fn write_srt(clip: &Clip, video: &Path) -> Result<PathBuf> {
    let mut file = Builder::new()
        .prefix(".clipper-")
        .suffix(".srt")
        .tempfile_in(video.parent().context("No export folder")?)?;
    let mut count = 0;
    for line in clip.visible_lines() {
        let start = line.start.max(clip.start) - clip.start;
        let end = line.end.min(clip.end) - clip.start;
        let text = line.text.split_whitespace().collect::<Vec<_>>().join(" ");
        if end <= start || text.is_empty() {
            continue;
        }
        count += 1;
        writeln!(
            file,
            "{count}\n{} --> {}\n{text}\n",
            srt_time(start),
            srt_time(end)
        )?;
    }
    ensure!(
        count > 0,
        "No speech timestamps in this clip. Enable transcription and rescan."
    );
    file.flush()?;
    let target = video.with_extension("srt");
    file.persist_noclobber(&target)
        .context("Could not save matching subtitles; check for an existing SRT")?;
    Ok(target)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::Line;
    #[test]
    fn template_cannot_escape_folder_or_name_devices() {
        let clip = Clip {
            source: "01.match.mkv".into(),
            ..Default::default()
        };
        for name in [
            "../..\\outside",
            "C:\\escape",
            "{source}:/",
            "NUL",
            "CON.log",
        ] {
            let opts = Export {
                template: name.into(),
                ..Default::default()
            };
            let out = filename(&clip, 3, &opts).unwrap();
            assert_eq!(Path::new(&out).components().count(), 1);
            assert!(!out.contains(['/', '\\', ':']));
            assert!(!out.starts_with("CON.") && !out.starts_with("NUL."));
        }
        assert!(
            filename(
                &clip,
                1,
                &Export {
                    template: "{unknown}".into(),
                    ..Default::default()
                }
            )
            .is_err()
        );
    }
    #[test]
    fn vertical_hevc_uses_its_own_probe_and_copy_cannot_drift_from_captions() {
        let mut opts = Export {
            folder: "clips".into(),
            subtitles: true,
            ..Default::default()
        };
        assert!(opts.validate().is_err());
        opts.format = Format::VerticalHevc;
        opts.validate().unwrap();
        assert_eq!(opts.codec(), Codec::Hevc);
        assert_eq!(opts.format.dimensions(), Some((1080, 1920)));
        opts.template = "{game}_{index:02d}_{peak}_{duration}_{tag}".into();
        let clip = Clip {
            source: "Rounds/clip.mp4".into(),
            start: 1.,
            peak: 3.,
            end: 6.,
            tags: "win, game".into(),
            ..Default::default()
        };
        assert_eq!(
            filename(&clip, 2, &opts).unwrap(),
            "Rounds_02_00-03_00-05_win.mp4"
        );
    }
    #[test]
    fn framing_preview_uses_local_time_and_ignores_invalid_camera_paths() {
        let mut clip = Clip {
            start: 36.,
            end: 42.,
            focus_x: 0.4,
            focus_path: vec![[0., 0.05], [3., 0.5], [6., 0.95]],
            ..Default::default()
        };
        let mut opt = Export {
            format: Format::Vertical,
            ..Default::default()
        };
        let aspect = 16. / 9.;
        let center = |uv: [f32; 4]| (uv[0] + uv[2]) / 2.;
        assert_eq!(preview_crop(&clip, &opt, aspect, 36.)[0], 0.);
        assert!((center(preview_crop(&clip, &opt, aspect, 37.5)) - 0.275).abs() < 0.001);
        assert_eq!(preview_crop(&clip, &opt, aspect, 42.)[2], 1.);
        assert!(video_filter(&clip, &opt).contains("if(lt(t,3.000)"));
        clip.focus_path[1][0] = f32::NAN;
        assert!((center(preview_crop(&clip, &opt, aspect, 39.)) - 0.4).abs() < 0.001);
        assert!(!video_filter(&clip, &opt).contains("if(lt"));
        opt.framing = Framing::Fit;
        assert_eq!(preview_crop(&clip, &opt, aspect, 39.), [0., 0., 1., 1.]);
        opt.framing = Framing::Right;
        opt.format = Format::Landscape;
        let tall = preview_crop(&clip, &opt, 9. / 16., 39.);
        assert_eq!([tall[0], tall[2]], [0., 1.]);
        assert!((tall[1] + tall[3] - 1.).abs() < 0.001);
    }
    #[test]
    fn publishing_never_clobbers_a_sibling() {
        let dir = tempfile::tempdir().unwrap();
        let target = dir.path().join("file.mp4");
        fs::write(&target, "first").unwrap();
        let temp = tempfile::NamedTempFile::new_in(dir.path())
            .unwrap()
            .into_temp_path();
        fs::write(&temp, "second").unwrap();
        assert_eq!(
            publish(temp, &target).unwrap(),
            dir.path().join("file_2.mp4")
        );
        assert_eq!(fs::read(&target).unwrap(), b"first");
    }
    #[test]
    fn subtitles_are_local_to_the_cut_and_never_overwritten() {
        let dir = tempfile::tempdir().unwrap();
        let clip = Clip {
            start: 10.,
            end: 12.,
            transcript: vec![
                Line {
                    start: 3.,
                    end: 5.,
                    text: "outside".into(),
                },
                Line {
                    start: 9.,
                    end: 13.,
                    text: "all clear".into(),
                },
            ],
            ..Default::default()
        };
        let path = dir.path().join("test.mp4");
        let srt = write_srt(&clip, &path).unwrap();
        assert_eq!(
            fs::read_to_string(srt).unwrap(),
            "1\n00:00:00,000 --> 00:00:02,000\nall clear\n\n"
        );
        assert!(write_srt(&clip, &path).is_err());
    }
}
