//! FFmpeg is invoked directly with argument arrays. A recording never becomes
//! a command line, a network request, or a filter expression.
use crate::job::{self, Stop};
use crate::model::{Media, label};
use anyhow::{Context, Result, ensure};
use serde_json::Value;
use std::collections::HashSet;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::UNIX_EPOCH;

pub const EXTENSIONS: &[&str] = &[
    "mp4", "mkv", "mov", "avi", "webm", "m4v", "ts", "mts", "m2ts", "flv",
];

/// PCM has no timestamps. Preserve gaps, including a delayed first packet,
/// relative to the requested seek. Use the same clock for analysis, playback
/// and re-encoding, with a separate filter for each mapped audio stream.
pub(crate) const AUDIO_SYNC: &str = "aresample=async=1000:first_pts=0";

fn video_start(format: &Value, video: &Value, duration: f64) -> f64 {
    let start = |v: &Value| {
        v["start_time"]
            .as_str()?
            .parse::<f64>()
            .ok()
            .filter(|t| t.is_finite())
    };
    match (start(format), start(video)) {
        (Some(origin), Some(first)) if (0.0..=duration).contains(&(first - origin)) => {
            first - origin
        }
        _ => 0.,
    }
}

/// Demuxer seeking, even to zero, can jump to the first video keyframe and
/// discard earlier sound. Before that frame, read from the beginning and
/// shift both tracks together. Return the extra input time to read.
pub(crate) fn seek(cmd: &mut Command, media: &Media, at: f64) -> f64 {
    if at <= 0. {
        return 0.;
    }
    if at < media.first_picture() {
        cmd.args(["-itsoffset", &format!("-{}", seconds(at))]);
        return at;
    }
    cmd.args(["-ss", &seconds(at)]);
    0.
}

/// A raw frame pipe has no timestamps, and an MP4 with no audio would
/// otherwise lose its leading gap. Only rebase the first picture when we
/// also insert the measured gap. Ordinary seeks keep the decoder's clock.
pub(crate) fn picture_intro(media: &Media, at: f64) -> String {
    if media.first_picture() > at {
        format!(
            "setpts=PTS-STARTPTS,tpad=start_duration={}:color=black,",
            seconds(media.first_picture() - at)
        )
    } else {
        String::new()
    }
}

/// Fit the displayed picture into an even, square-pixel box. The coded
/// dimensions alone can squeeze anamorphic recordings. Use the display
/// aspect after FFmpeg's autorotation and keep older FFmpeg builds usable.
pub(crate) fn fit_picture(w: u32, h: u32) -> String {
    format!(
        "scale=w='max(2,2*round(min({w},{h}*dar)/2))':h='max(2,2*round(min({h},{w}/dar)/2))',setsar=1"
    )
}

fn rotation_degrees(video: &Value) -> i16 {
    // Prefer the display matrix, including an explicit zero, to a legacy tag.
    video["side_data_list"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|side| &side["rotation"])
        .chain([&video["tags"]["rotate"]])
        .filter_map(|v| v.as_f64().or_else(|| v.as_str()?.parse().ok()))
        .find(|angle| angle.is_finite())
        .map_or(0, |angle| (angle.round() % 360.) as i16)
}

pub fn supported(path: &Path) -> bool {
    path.extension()
        .and_then(|s| s.to_str())
        .is_some_and(|ext| {
            EXTENSIONS
                .iter()
                .any(|known| ext.eq_ignore_ascii_case(known))
        })
}

pub fn local_file(path: &Path) -> Result<()> {
    ensure!(
        supported(path) && path.is_file(),
        "Choose an existing video file: {}",
        path.display()
    );
    Ok(())
}

pub fn stamp(path: &Path) -> Result<(u64, u64)> {
    let meta = fs::metadata(path).with_context(|| format!("Reading {}", label(path)))?;
    Ok((
        meta.len(),
        meta.modified()?
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis() as u64,
    ))
}

pub fn check_source(path: &Path, media: &Media) -> Result<()> {
    local_file(path)?;
    let (size, modified) = stamp(path)?;
    ensure!(
        (media.size_bytes == 0 || media.size_bytes == size)
            && (media.modified_ms == 0 || media.modified_ms == modified),
        "{} has changed since the scan. Scan it again before exporting.",
        label(path)
    );
    Ok(())
}

fn linked(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        meta.file_attributes() & 0x400 != 0
    }
    #[cfg(not(windows))]
    meta.file_type().is_symlink()
}

#[derive(Default)]
pub struct Inputs {
    pub files: Vec<PathBuf>,
    pub errors: Vec<String>,
}

/// Direct selections may be links; directory walks never follow embedded
/// links or Windows junctions. Only exclude *descendant* output folders.
pub fn discover(roots: &[PathBuf], recursive: bool, output: &Path, stop: &Stop) -> Result<Inputs> {
    let mut result = Inputs::default();
    let excluded = (!output.as_os_str().is_empty())
        .then(|| output.canonicalize().ok())
        .flatten();
    let mut seen = HashSet::new();
    let mut visited = HashSet::new();
    for root in roots {
        stop.check()?;
        let absolute = match root.canonicalize() {
            Ok(path) => path,
            Err(e) => {
                result.errors.push(format!("{}: {e}", root.display()));
                continue;
            }
        };
        if absolute.is_file() {
            if !supported(&absolute) {
                result
                    .errors
                    .push(format!("{}: unsupported video type", label(root)));
            } else if seen.insert(absolute.clone()) {
                result.files.push(absolute);
            }
            continue;
        }
        let mut dirs = vec![absolute];
        while let Some(dir) = dirs.pop() {
            stop.check()?;
            if !visited.insert(dir.clone()) {
                continue;
            }
            let entries = match fs::read_dir(&dir) {
                Ok(entries) => entries,
                Err(e) => {
                    result.errors.push(format!("{}: {e}", dir.display()));
                    continue;
                }
            };
            for entry in entries {
                stop.check()?;
                let path = match entry {
                    Ok(item) => item.path(),
                    Err(e) => {
                        result.errors.push(format!("{}: {e}", dir.display()));
                        continue;
                    }
                };
                let meta = match path.symlink_metadata() {
                    Ok(meta) => meta,
                    Err(e) => {
                        result.errors.push(format!("{}: {e}", path.display()));
                        continue;
                    }
                };
                if linked(&meta) || label(&path).starts_with(".clipper-") {
                    continue;
                }
                if meta.is_dir() && recursive && excluded.as_ref() != Some(&path) {
                    dirs.push(path);
                } else if meta.is_file() && supported(&path) && seen.insert(path.clone()) {
                    result.files.push(path);
                }
            }
        }
    }
    result
        .files
        .sort_by_cached_key(|p| p.to_string_lossy().to_lowercase());
    Ok(result)
}

#[derive(Clone, Debug)]
pub struct Tools {
    pub ffmpeg: PathBuf,
    pub ffprobe: PathBuf,
}

impl Tools {
    pub fn locate() -> Result<Self> {
        let mut dirs = Vec::new();
        if let Some(dir) = env::var_os("CLIPPER_FFMPEG_DIR") {
            dirs.push(PathBuf::from(dir));
        }
        if let Ok(path) = env::current_exe()
            && let Some(dir) = path.parent()
        {
            dirs.push(dir.join("bin"));
            dirs.push(dir.to_owned());
        }
        if let Ok(profile) = crate::storage::Profile::discover() {
            let package = crate::assets::Package::Ffmpeg;
            if package.status(&profile).installed {
                if let Some(pair) = Self::pair(&dirs) {
                    return Ok(pair);
                }
                dirs.push(
                    package
                        .verify(&profile, &job::Job::default())
                        .context("Run FFmpeg setup to repair the media tools")?,
                );
            }
        }
        if let Some(base) = env::var_os("LOCALAPPDATA") {
            dirs.push(PathBuf::from(base).join("Programs/Clipper/bin"));
        }
        if let Some(paths) = env::var_os("PATH") {
            dirs.extend(env::split_paths(&paths));
        }
        Self::pair(&dirs).context(
            "FFmpeg and ffprobe are missing. Use Set up FFmpeg, run `clipper setup --ffmpeg`, or set CLIPPER_FFMPEG_DIR."
        )
    }

    fn pair(dirs: &[PathBuf]) -> Option<Self> {
        for dir in dirs.iter().filter(|dir| dir.is_absolute()) {
            let ffmpeg = dir.join(format!("ffmpeg{}", env::consts::EXE_SUFFIX));
            let ffprobe = dir.join(format!("ffprobe{}", env::consts::EXE_SUFFIX));
            if ffmpeg.is_file() && ffprobe.is_file() {
                return Some(Self { ffmpeg, ffprobe });
            }
        }
        None
    }

    pub fn ff(&self) -> Command {
        let mut cmd = job::command(&self.ffmpeg);
        cmd.args(["-nostdin", "-hide_banner", "-loglevel", "error", "-nostats"]);
        cmd
    }

    pub fn input(cmd: &mut Command, path: &Path) {
        cmd.args(["-protocol_whitelist", "file,pipe", "-i"])
            .arg(path);
    }

    pub fn probe(&self, path: &Path, stop: &Stop) -> Result<Media> {
        local_file(path)?;
        let mut cmd = job::command(&self.ffprobe);
        cmd.args(["-v", "error", "-protocol_whitelist", "file,pipe", "-show_entries",
            "format=duration,start_time:stream=codec_type,codec_name,width,height,duration,start_time:stream_disposition=attached_pic:stream_side_data=rotation:stream_tags=rotate",
            "-of", "json", "-i"]).arg(path);
        let json: Value = serde_json::from_slice(&job::capture(&mut cmd, stop, 30, 2 << 20)?)?;
        let streams = json["streams"].as_array().context("No media streams")?;
        let video = streams
            .iter()
            .find(|s| s["codec_type"] == "video" && s["disposition"]["attached_pic"] != 1)
            .context("No video stream in this recording")?;
        let duration: f64 = json["format"]["duration"]
            .as_str()
            .and_then(|s| s.parse().ok())
            .or_else(|| video["duration"].as_str()?.parse().ok())
            .context("No usable duration. Finish recording first.")?;
        ensure!(
            duration.is_finite() && (0.1..=7. * 86400.).contains(&duration),
            "Invalid duration. Choose a finished recording up to seven days long."
        );
        let (size_bytes, modified_ms) = stamp(path)?;
        let width = video["width"].as_u64().unwrap_or_default() as u32;
        let height = video["height"].as_u64().unwrap_or_default() as u32;
        ensure!(width > 0 && height > 0, "Missing video dimensions");
        Ok(Media {
            duration,
            video_start: Some(video_start(&json["format"], video, duration)),
            width,
            height,
            rotation_degrees: rotation_degrees(video),
            size_bytes,
            modified_ms,
            audio_tracks: streams
                .iter()
                .filter(|s| s["codec_type"] == "audio")
                .count(),
            audio_tracks_known: true,
            video_codec: video["codec_name"].as_str().unwrap_or_default().to_owned(),
        })
    }

    pub fn frame(&self, path: &Path, at: f64, stop: &Stop) -> Result<Vec<u8>> {
        local_file(path)?;
        let mut cmd = self.ff();
        cmd.args(["-ss", &seconds(at), "-threads", "3"]);
        Self::input(&mut cmd, path);
        cmd.args([
            "-map",
            "0:V:0",
            "-frames:v",
            "1",
            "-vf",
            &fit_picture(960, 540),
            "-q:v",
            "3",
            "-c:v",
            "mjpeg",
            "-f",
            "image2pipe",
            "pipe:1",
        ]);
        let data = job::capture(&mut cmd, stop, 25, 8 << 20)?;
        ensure!(
            !data.is_empty(),
            "No picture at {}s. Try another time.",
            seconds(at)
        );
        Ok(data)
    }

    /// One bounded decode per window. Pin the first sample to time zero: after
    /// a seek between frames, rounding the first positive PTS up otherwise
    /// skips an entire sample interval (two seconds for a typical sheet).
    pub fn sheet(
        &self,
        path: &Path,
        media: &Media,
        start: f64,
        end: f64,
        stop: &Stop,
    ) -> Result<Vec<u8>> {
        local_file(path)?;
        ensure!(
            end > media.first_picture(),
            "No picture during this review window"
        );
        let length = (end - start).max(0.1);
        let filter = format!(
            "{}fps={:.8}:start_time=0:round=up,{},pad=416:234:(ow-iw)/2:(oh-ih)/2,tile=3x2:nb_frames=6:padding=2:color=black",
            picture_intro(media, start),
            6. / length,
            fit_picture(416, 234)
        );
        let mut cmd = self.ff();
        let extra = seek(&mut cmd, media, start);
        cmd.args(["-t", &seconds(length + extra), "-threads", "4"]);
        Self::input(&mut cmd, path);
        cmd.args([
            "-map",
            "0:V:0",
            "-vf",
            &filter,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            "-c:v",
            "mjpeg",
            "-f",
            "image2pipe",
            "pipe:1",
        ]);
        let data = job::capture(&mut cmd, stop, 120, 8 << 20)?;
        ensure!(!data.is_empty(), "No frames for AI review");
        Ok(data)
    }

    pub fn audio(
        &self,
        path: &Path,
        media: &Media,
        track: usize,
        start: f64,
        length: f64,
    ) -> Command {
        let mut cmd = self.ff();
        let extra = seek(&mut cmd, media, start);
        cmd.args(["-t", &seconds(length + extra), "-threads", "2"]);
        Self::input(&mut cmd, path);
        cmd.args([
            // Bound the resampled output as well as the input packets.
            "-t",
            &seconds(length),
            "-map",
            &format!("0:a:{track}"),
            "-vn",
            "-af",
            AUDIO_SYNC,
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
        ]);
        cmd
    }
}

pub fn seconds(n: f64) -> String {
    format!("{:.6}", n.max(0.))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn first_picture_uses_the_container_clock_and_ignores_bad_values() {
        let origin = serde_json::json!({"start_time": "120.750"});
        let video = |start| serde_json::json!({"start_time":start});
        assert_eq!(video_start(&origin, &video("121.25"), 4.), 0.5);
        for start in ["N/A", "NaN", "inf", "119", "130"] {
            assert_eq!(video_start(&origin, &video(start), 4.), 0.);
        }
        assert_eq!(video_start(&Value::Null, &video("2"), 4.), 0.);
    }

    #[test]
    fn display_matrix_overrides_rotation_tags_including_explicit_zero() {
        let mut data = serde_json::json!({"tags":{"rotate": "-90.0"}});
        assert_eq!(rotation_degrees(&data), -90);
        data["side_data_list"] = serde_json::json!([{}, {"rotation": 0}]);
        assert_eq!(rotation_degrees(&data), 0);
        data["side_data_list"][1]["rotation"] = serde_json::json!(90);
        assert_eq!(rotation_degrees(&data), 90);
        for (angle, size) in [
            (-90, (720, 1280)),
            (90, (720, 1280)),
            (270, (720, 1280)),
            (180, (1280, 720)),
        ] {
            let media = Media {
                width: 1280,
                height: 720,
                rotation_degrees: angle,
                ..Default::default()
            };
            assert_eq!(media.oriented_size(), size);
        }
    }

    #[test]
    fn recursive_scan_deduplicates_excludes_destination_and_ignores_staging() {
        let root = tempfile::tempdir().unwrap();
        let base = root.path().to_owned();
        let out = base.join("exports");
        fs::create_dir(&out).unwrap();
        for name in [
            "test.MKV",
            "a.webm",
            "exports/clip.mp4",
            "notes.txt",
            ".clipper-123.mp4",
        ] {
            fs::write(base.join(name), b"").unwrap();
        }
        let inputs = discover(
            &[base.clone(), base.join("test.MKV")],
            true,
            &out,
            &Stop::default(),
        )
        .unwrap();
        assert_eq!(
            inputs.files.iter().map(|p| label(p)).collect::<Vec<_>>(),
            ["a.webm", "test.MKV"]
        );
    }
    #[test]
    fn detects_replaced_media() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("media.mp4");
        fs::write(&path, b"original").unwrap();
        let info = Media {
            size_bytes: 8,
            ..Default::default()
        };
        assert!(check_source(&path, &info).is_ok());
        fs::write(&path, b"replaced material").unwrap();
        assert!(check_source(&path, &info).is_err());
    }
}
