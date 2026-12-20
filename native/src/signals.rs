//! Stream decoded samples into half-second bins. The only video frames kept
//! during analysis are the two small grayscale images used for differencing.
use crate::{
    job::{self, Job},
    media::Tools,
    model::{Detection, Media},
};
use anyhow::{Result, ensure};
use std::{io::Read, path::Path, time::Duration};

const HZ: f64 = 2.;
const W: usize = 112;
const H: usize = 64;

#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct Tick {
    pub audio: f32,
    pub motion: f32,
    pub x: f32,
}

impl Tick {
    pub fn strength(self) -> f32 {
        let high = self.audio.max(self.motion);
        let low = self.audio.min(self.motion);
        (0.85 * high + 0.24 * low).clamp(0., 1.)
    }
    pub fn why(self) -> &'static str {
        if self.audio > 0.53 && self.motion > 0.53 {
            "Audio and motion peak"
        } else if self.audio > self.motion {
            "Audio peak"
        } else {
            "Motion peak"
        }
    }
}

#[derive(Debug)]
pub(crate) struct Track {
    pub ticks: Vec<Tick>,
    pub duration: f64,
}

fn chunk(reader: &mut impl Read, buf: &mut [u8]) -> Result<usize> {
    let mut offset = 0;
    while offset < buf.len() {
        let n = reader.read(&mut buf[offset..])?;
        if n == 0 {
            break;
        }
        offset += n;
    }
    Ok(offset)
}

fn audio_level(bytes: &[u8]) -> f32 {
    let mut sum = 0.0_f64;
    let mut peak = 0.;
    for pair in bytes.chunks_exact(2) {
        let v = f64::from(i16::from_le_bytes([pair[0], pair[1]])) / 32768.;
        sum += v * v;
        peak = v.abs().max(peak);
    }
    let rms = (sum / (bytes.len() / 2).max(1) as f64).sqrt();
    // dB above the noise floor. Combine the block RMS with short transients.
    (60. + 20. * (0.85 * rms + 0.15 * peak).max(0.001).log10()).max(0.) as f32
}

fn movement(a: &[u8], b: &[u8]) -> (f32, f32) {
    let mut total = 0_u64;
    let mut weighted_x = 0_u64;
    // Suppress the outermost HUD, letterbox edges and tiny codec fluctuations.
    for y in 3..H - 3 {
        for x in 3..W - 3 {
            let index = y * W + x;
            let diff = a[index].abs_diff(b[index]).saturating_sub(7);
            let weight = u64::from(diff);
            total += weight;
            weighted_x += x as u64 * weight;
        }
    }
    let location = if total == 0 {
        0.5
    } else {
        weighted_x as f32 / total as f32 / (W - 1) as f32
    };
    (total as f32 / ((W - 6) * (H - 6)) as f32, location)
}

/// Relative loudness and motion are calibrated per recording. Flat recordings
/// contribute nothing, even when the underlying tone is loud.
fn normalize(values: &mut [f32], minimum_span: f32) {
    if values.is_empty() {
        return;
    }
    let mut order = values.to_vec();
    order.sort_unstable_by(f32::total_cmp);
    let low = order[(order.len() - 1) / 5];
    let high = order[(order.len() - 1) * 98 / 100];
    let span = (high - low).max(minimum_span);
    for value in values {
        *value = ((*value - low) / span).clamp(0., 1.);
    }
}

fn audio(
    tools: &Tools,
    path: &Path,
    info: &Media,
    settings: &Detection,
    job: &Job,
) -> Result<Vec<f32>> {
    if info.audio_tracks == 0 {
        return Ok(Vec::new());
    }
    ensure!(
        settings.track < info.audio_tracks,
        "Audio track {} is unavailable. This file has {}.",
        settings.track + 1,
        info.audio_tracks
    );
    let mut cmd = tools.audio(path, info, settings.track, 0., info.duration);
    cmd.args(["-f", "s16le", "pipe:1"]);
    let limit = (info.duration * HZ).ceil() as usize + 4;
    let timeout = Duration::from_secs((info.duration as u64 * 2).max(90));
    job.progress(0., "Measuring audio");
    let mut values = job::stream(&mut cmd, &job.stop, timeout, |mut reader| {
        let mut values = Vec::with_capacity(limit);
        let mut buf = [0u8; 16_000];
        loop {
            let n = chunk(&mut reader, &mut buf)?;
            if n < 2 {
                break;
            }
            ensure!(values.len() < limit, "Audio exceeds the recording duration");
            values.push(audio_level(&buf[..n]));
            if values.len() % 32 == 0 {
                job.progress(values.len() as f32 / limit as f32, "Measuring audio");
            }
        }
        Ok(values)
    })?;
    normalize(&mut values, 12.);
    Ok(values)
}

fn video(
    tools: &Tools,
    path: &Path,
    info: &Media,
    settings: &Detection,
    job: &Job,
) -> Result<Vec<(f32, f32)>> {
    let mut cmd = tools.ff();
    cmd.args(["-threads", &settings.threads().to_string()]);
    if settings.low_power {
        cmd.args(["-skip_frame", "noref"]);
    }
    Tools::input(&mut cmd, path);
    let filter =
        format!("fps=2:start_time=0:round=up,scale={W}:{H}:flags=fast_bilinear,format=gray");
    cmd.args([
        "-map",
        "0:V:0",
        "-an",
        "-filter_threads",
        "1",
        "-vf",
        &filter,
        "-threads",
        "1",
        "-f",
        "rawvideo",
        "pipe:1",
    ]);
    let limit = (info.duration * HZ).ceil() as usize + 8;
    let timeout = Duration::from_secs((info.duration as u64 * 6).max(120));
    job.progress(0., "Measuring motion");
    let mut result = job::stream(&mut cmd, &job.stop, timeout, |mut reader| {
        let mut result = Vec::with_capacity(limit);
        let mut frame = [0u8; W * H];
        let mut prev = [0u8; W * H];
        loop {
            let n = chunk(&mut reader, &mut frame)?;
            if n == 0 {
                break;
            }
            ensure!(
                n == frame.len() && result.len() < limit,
                "Unexpected frame data from FFmpeg"
            );
            result.push(if result.is_empty() {
                (0., 0.5)
            } else {
                movement(&frame, &prev)
            });
            std::mem::swap(&mut frame, &mut prev);
            if result.len() % 12 == 0 {
                job.progress(result.len() as f32 / limit as f32, "Measuring motion");
            }
        }
        Ok(result)
    })?;
    ensure!(!result.is_empty(), "FFmpeg could not decode a picture");
    let mut levels: Vec<_> = result.iter().map(|x| x.0).collect();
    normalize(&mut levels, 9.);
    for (pair, level) in result.iter_mut().zip(levels) {
        pair.0 = level;
    }
    Ok(result)
}

impl Track {
    pub fn analyze(
        tools: &Tools,
        path: &Path,
        info: &Media,
        settings: &Detection,
        job: &Job,
    ) -> Result<Self> {
        let sound = audio(tools, path, info, settings, &job.part(0., 0.22))?;
        let frames = video(tools, path, info, settings, &job.part(0.22, 1.))?;
        let bins = (info.duration * HZ).ceil() as usize;
        let ticks = (0..bins)
            .map(|i| {
                let (motion, x) = frames.get(i).copied().unwrap_or((0., 0.5));
                Tick {
                    audio: sound.get(i).copied().unwrap_or(0.),
                    motion,
                    x,
                }
            })
            .collect();
        job.progress(1., "Signals ready");
        Ok(Self {
            ticks,
            duration: info.duration,
        })
    }

    fn index(&self, at: f64) -> usize {
        ((at.max(0.) * HZ) as usize).min(self.ticks.len().saturating_sub(1))
    }
    pub fn time(&self, index: usize) -> f64 {
        ((index as f64 + 0.5) / HZ).min(self.duration)
    }
    pub fn near(&self, at: f64, span: f64) -> Tick {
        self.ticks[self.index(at - span)..=self.index(at + span)]
            .iter()
            .copied()
            .max_by(|a, b| a.strength().total_cmp(&b.strength()))
            .unwrap_or_default()
    }
    pub fn peaks(&self, sensitivity: u8, limit: usize, gap: f64) -> Vec<usize> {
        let threshold = 0.76 - 0.0054 * sensitivity as f32;
        let mut candidates = Vec::new();
        let mut prev = 0.;
        for (i, tick) in self.ticks.iter().enumerate() {
            let score = tick.strength();
            let next = self.ticks.get(i + 1).map_or(0., |t| t.strength());
            if score >= threshold && score > prev && score >= next {
                candidates.push(i);
            }
            prev = score;
        }
        candidates.sort_unstable_by(|&a, &b| {
            self.ticks[b]
                .strength()
                .total_cmp(&self.ticks[a].strength())
                .then_with(|| a.cmp(&b))
        });
        let mut chosen: Vec<usize> = Vec::with_capacity(limit);
        for index in candidates {
            if chosen
                .iter()
                .all(|&i| (i.abs_diff(index) as f64) / HZ >= gap)
            {
                chosen.push(index);
                if chosen.len() >= limit {
                    break;
                }
            }
        }
        chosen
    }

    /// Smooth weighted motion into at most 16 camera moves. Times are
    /// relative to the cut; broad camera pans naturally remain near center.
    pub fn focus(&self, start: f64, end: f64) -> (f32, Vec<[f32; 2]>) {
        let steps = ((end - start) / 1.5).ceil().clamp(1., 16.) as usize;
        let step = (end - start) / steps as f64;
        let mut path: Vec<[f32; 2]> = Vec::new();
        let mut center = 0.5_f32;
        let mut mean = 0.;
        for i in 0..=steps {
            let time = step * i as f64;
            let t = start + time;
            let slice = &self.ticks[self.index(t - step)..=self.index(t + step)];
            let (mut weight, mut x) = (0., 0.);
            for tick in slice {
                let w = tick.motion * tick.motion;
                x += w * tick.x;
                weight += w;
            }
            if weight >= 0.08 {
                let target = (x / weight).clamp(0.18, 0.82);
                if i == 0 {
                    center = target;
                } else if (target - center).abs() > 0.025 {
                    center += (0.56 * (target - center)).clamp(-0.095, 0.095);
                }
            }
            mean += center;
            path.push([time as f32, center]);
        }
        (mean / path.len() as f32, path)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn flat_recordings_are_not_highlights() {
        let mut data = vec![29.; 120];
        normalize(&mut data, 4.);
        assert!(data.iter().all(|&n| n == 0.));
        assert_eq!(audio_level(&[0; 100]), 0.);
        assert_eq!(movement(&[22; W * H], &[22; W * H]), (0., 0.5));
    }
    #[test]
    fn loud_events_are_separated_and_ranked() {
        let mut track = Track {
            ticks: vec![Tick::default(); 50],
            duration: 25.,
        };
        track.ticks[11].audio = 0.9;
        track.ticks[12].audio = 0.8;
        track.ticks[14].motion = 1.;
        track.ticks[40].motion = 0.7;
        assert_eq!(track.peaks(50, 5, 5.), [14, 40]);
        assert_eq!(track.peaks(1, 5, 5.), [14]);
    }
    #[test]
    fn focus_path_is_local_bounded_and_tracks_the_subject() {
        let mut track = Track {
            ticks: vec![
                Tick {
                    audio: 0.,
                    motion: 1.,
                    x: 0.2
                };
                200
            ],
            duration: 100.,
        };
        for tick in &mut track.ticks[60..] {
            tick.x = 0.8;
        }
        let (_, path) = track.focus(10., 70.);
        assert!(path.len() <= 17);
        assert_eq!(path[0][0], 0.);
        assert_eq!(path.last().unwrap()[0], 60.);
        assert!(path[0][1] < 0.3 && path.last().unwrap()[1] > 0.65);
        assert!(path.windows(2).all(|p| (p[0][1] - p[1][1]).abs() < 0.1));
    }
}
