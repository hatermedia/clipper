//! Bounded media pipes for the workbench. Video and audio share an absolute
//! source position and the same end point. No temporary media files are needed.
use crate::{
    job::{self, Stop},
    media::{AUDIO_SYNC, Tools, check_source, fit_picture, picture_intro, seconds, seek},
    model::{Clip, Media},
};
use anyhow::{Context, Result, ensure};
use std::{
    io::{BufRead, BufReader, Read},
    process::Command,
    time::Duration,
};

pub const FPS: u32 = 24;
pub const AUDIO_HZ: u32 = 48_000;
pub const CHANNELS: u16 = 2;

pub struct Picture {
    pub number: u64,
    pub size: [usize; 2],
    pub rgb: Vec<u8>,
}

fn recording(tools: &Tools, clip: &Clip, stop: &Stop) -> Result<Media> {
    clip.validate()?;
    check_source(&clip.source, &clip.media)?;
    // Older reviews can lack picture timing even when the track count is known.
    if clip.media.needs_probe() {
        tools.probe(&clip.source, stop)
    } else {
        Ok(clip.media.clone())
    }
}

pub enum Still {
    Frame(Picture),
    BeforePicture(f64),
}

/// A single-frame decoder returns the first available frame *after* a seek.
/// During an audio intro that would display a future picture at the cursor.
pub fn still(tools: &Tools, clip: &Clip, at: f64, stop: &Stop) -> Result<Still> {
    let media = recording(tools, clip, stop)?;
    ensure!(
        (clip.start..=clip.end).contains(&at),
        "Seek within the selected clip"
    );
    let first = media.first_picture();
    if at < first || clip.end <= first {
        return Ok(Still::BeforePicture(first));
    }
    let seek = at.min((clip.end - 0.07).max(first).max(clip.start));
    let bytes = tools.frame(&clip.source, seek, stop)?;
    let image = image::load_from_memory(&bytes)?.into_rgb8();
    Ok(Still::Frame(Picture {
        number: 0,
        size: [image.width() as usize, image.height() as usize],
        rgb: image.into_raw(),
    }))
}

fn input(tools: &Tools, clip: &Clip, at: f64, stop: &Stop) -> Result<(Command, Media)> {
    ensure!(
        (clip.start..clip.end).contains(&at),
        "Seek within the selected clip"
    );
    let media = recording(tools, clip, stop)?;
    let mut cmd = tools.ff();
    seek(&mut cmd, &media, at);
    cmd.args(["-threads", "3"]);
    Tools::input(&mut cmd, &clip.source);
    cmd.args(["-t", &seconds(clip.end - at)]);
    Ok((cmd, media))
}

fn timeout(clip: &Clip, at: f64) -> Duration {
    Duration::from_secs_f64((clip.end - at) * 2. + 30.)
}

// PPM carries the dimensions after rotation and scaling. Parsing this small
// FFmpeg-generated header avoids assumptions based on the encoded dimensions.
fn line(reader: &mut impl BufRead) -> Result<String> {
    let mut line = String::new();
    reader.take(64).read_line(&mut line)?;
    ensure!(line.ends_with('\n'), "Incomplete preview image header");
    Ok(line)
}

fn picture(reader: &mut impl BufRead, number: u64) -> Result<Option<Picture>> {
    if reader.fill_buf()?.is_empty() {
        return Ok(None);
    }
    ensure!(line(reader)? == "P6\n", "Unexpected preview format");
    let dims = line(reader)?;
    let (w, h) = dims.trim().split_once(' ').context("Missing image size")?;
    let size = [w.parse::<usize>()?, h.parse::<usize>()?];
    ensure!(
        (1..=960).contains(&size[0]) && (1..=540).contains(&size[1]) && line(reader)? == "255\n",
        "Invalid preview dimensions"
    );
    let mut rgb = vec![0; size[0] * size[1] * 3];
    reader.read_exact(&mut rgb)?;
    Ok(Some(Picture { number, size, rgb }))
}

pub fn video(
    tools: &Tools,
    clip: &Clip,
    at: f64,
    stop: &Stop,
    mut emit: impl FnMut(Picture) -> Result<()> + Send,
) -> Result<()> {
    let (mut cmd, media) = input(tools, clip, at, stop)?;
    media.check_video_end(clip.end)?;
    cmd.args([
        "-map",
        "0:V:0",
        "-an",
        "-vf",
        &format!(
            "{}fps={FPS}:start_time=0,{}",
            picture_intro(&media, at),
            fit_picture(960, 540)
        ),
        "-pix_fmt",
        "rgb24",
        "-c:v",
        "ppm",
        "-f",
        "image2pipe",
        "pipe:1",
    ]);
    job::stream(&mut cmd, stop, timeout(clip, at), |out| {
        let mut reader = BufReader::with_capacity(128 * 1024, out);
        let mut count = 0;
        while let Some(frame) = picture(&mut reader, count)? {
            stop.check()?;
            emit(frame)?;
            count += 1;
        }
        ensure!(
            count > 0,
            "No video at this time. Seek to an earlier frame."
        );
        Ok(())
    })
}

pub fn audio(
    tools: &Tools,
    clip: &Clip,
    track: usize,
    at: f64,
    stop: &Stop,
    mut emit: impl FnMut(Vec<f32>) -> Result<()> + Send,
) -> Result<()> {
    ensure!(
        clip.media.can_select_audio(track),
        "Missing preview audio track"
    );
    let (mut cmd, _) = input(tools, clip, at, stop)?;
    cmd.args([
        "-map",
        &format!("0:a:{track}"),
        "-vn",
        "-af",
        AUDIO_SYNC,
        "-ac",
        &CHANNELS.to_string(),
        "-ar",
        &AUDIO_HZ.to_string(),
        "-f",
        "f32le",
        "pipe:1",
    ]);
    job::stream(&mut cmd, stop, timeout(clip, at), |mut out| {
        // Twenty milliseconds of interleaved stereo per packet.
        let mut bytes = vec![0; (AUDIO_HZ as usize / 50) * CHANNELS as usize * 4];
        loop {
            stop.check()?;
            let mut n = 0;
            while n < bytes.len() {
                let len = out.read(&mut bytes[n..])?;
                if len == 0 {
                    break;
                }
                n += len;
            }
            if n == 0 {
                break;
            }
            ensure!(n % (4 * CHANNELS as usize) == 0, "Truncated audio packet");
            let samples = bytes[..n]
                .chunks_exact(4)
                .map(|v| f32::from_le_bytes([v[0], v[1], v[2], v[3]]))
                .collect();
            emit(samples)?;
        }
        Ok(())
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_short_or_unbounded_frames_before_allocating() {
        for mut data in [
            b"P6\n99999999 400\n255\n".as_slice(),
            b"P6\n-1 4\n255\n",
            b"P6\n640 400\n255\nabc",
            b"P6\n2 2",
        ] {
            assert!(picture(&mut data, 0).is_err());
        }
        let mut stream = b"P6\n1 1\n255\nabcP6\n1 1\n255\ndef".as_slice();
        assert_eq!(picture(&mut stream, 0).unwrap().unwrap().rgb, b"abc");
        assert_eq!(picture(&mut stream, 1).unwrap().unwrap().rgb, b"def");
        assert!(picture(&mut stream, 2).unwrap().is_none());
    }
}
