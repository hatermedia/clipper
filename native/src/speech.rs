//! CPU transcription in bounded, disposable chunks. Timestamps in the scan
//! always refer to the source recording, including when the audio is trimmed.
use crate::{
    assets,
    job::{self, Job},
    media::Tools,
    model::{Clip, Detection, Line, Media, clock},
    storage::Profile,
};
use anyhow::{Context, Result, ensure};
use serde::Deserialize;
use std::{fs, path::Path};

const CHUNK: f64 = 10. * 60.;

#[derive(Deserialize)]
struct Transcript {
    transcription: Vec<Segment>,
}
#[derive(Deserialize)]
struct Segment {
    offsets: Offsets,
    text: String,
}
#[derive(Deserialize)]
struct Offsets {
    from: i64,
    to: i64,
}

fn parse(data: &[u8], offset: f64, length: f64) -> Result<Vec<Line>> {
    let transcript: Transcript =
        serde_json::from_slice(data).context("Invalid whisper.cpp output")?;
    let mut lines = Vec::new();
    for part in transcript.transcription {
        let start = offset + (part.offsets.from as f64 / 1000.).clamp(0., length);
        let end = offset + (part.offsets.to as f64 / 1000.).clamp(0., length);
        let text = part.text.split_whitespace().collect::<Vec<_>>().join(" ");
        if text.is_empty()
            || end <= start
            || matches!(
                text.to_ascii_lowercase().as_str(),
                "[blank_audio]" | "[silence]" | "[music]" | "(music)"
            )
        {
            continue;
        }
        lines.push(Line { start, end, text });
    }
    Ok(lines)
}

pub fn transcribe(
    tools: &Tools,
    profile: &Profile,
    source: &Path,
    info: &Media,
    settings: &Detection,
    job: &Job,
) -> Result<Vec<Line>> {
    if info.audio_tracks == 0 || !settings.transcribe {
        return Ok(Vec::new());
    }
    let (exe, weights) = assets::speech(profile, settings.speech, &job.part(0., 0.04))?;
    let work = tempfile::Builder::new()
        .prefix("clipper-speech-")
        .tempdir()?;
    let wav = work.path().join("speech.wav");
    let prefix = work.path().join("words");
    let json = work.path().join("words.json");
    let mut lines = Vec::new();
    let count = (info.duration / CHUNK).ceil() as usize;
    for index in 0..count {
        let start = index as f64 * CHUNK;
        let length = (info.duration - start).min(CHUNK);
        let part = job.part(0.04, 1.).item(index, count);
        part.check()?;
        part.progress(0., "Preparing speech audio");
        let mut audio = tools.audio(source, info, settings.track, start, length);
        job::run(audio.args(["-y", "-f", "wav"]).arg(&wav), &part.stop, 120)?;
        if wav.metadata()?.len() < 3200 {
            continue;
        }
        if json.try_exists()? {
            fs::remove_file(&json)?;
        }
        let message = format!(
            "Transcribing {} to {} ({}/{})",
            clock(start),
            clock(start + length),
            index + 1,
            count
        );
        part.progress(0.08, &message);
        let mut cmd = job::command(&exe);
        cmd.current_dir(exe.parent().context("Missing speech runtime directory")?)
            .arg("-m")
            .arg(&weights)
            .args([
                "-ng",
                "-l",
                &settings.language,
                "-t",
                &settings.threads().to_string(),
                "-bs",
                "1",
                "-bo",
                "1",
                "-nf",
                "-oj",
                "-of",
            ])
            .arg(&prefix)
            .arg("-f")
            .arg(&wav)
            .arg("-np");
        job::run(&mut cmd, &part.stop, (length as u64 * 8).max(120))?;
        ensure!(
            json.metadata()
                .context("No transcript from whisper.cpp")?
                .len()
                <= 16 << 20,
            "Transcript is too large"
        );
        lines.extend(parse(&fs::read(&json)?, start, length)?);
        part.progress(1., &message);
    }
    Ok(lines)
}

/// Provide a finite WAV header; a pipe-produced WAV normally has an unknown
/// size, which some audio projectors cannot read reliably.
pub fn reaction_sample(tools: &Tools, clip: &Clip, track: usize, job: &Job) -> Result<Vec<u8>> {
    let mut cmd = tools.audio(
        &clip.source,
        &clip.media,
        track,
        (clip.peak - 2.).max(0.),
        5.,
    );
    let pcm = job::capture(cmd.args(["-f", "s16le", "pipe:1"]), &job.stop, 25, 320_000)?;
    ensure!(
        pcm.len() >= 3200,
        "Not enough audio near the selected moment"
    );
    Ok(wav_header(&pcm))
}

fn wav_header(pcm: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(pcm.len() + 44);
    out.extend_from_slice(b"RIFF");
    out.extend_from_slice(&(36 + pcm.len() as u32).to_le_bytes());
    out.extend_from_slice(b"WAVEfmt ");
    out.extend_from_slice(&16u32.to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes()); // PCM
    out.extend_from_slice(&1u16.to_le_bytes()); // mono
    out.extend_from_slice(&16000u32.to_le_bytes());
    out.extend_from_slice(&32000u32.to_le_bytes());
    out.extend_from_slice(&2u16.to_le_bytes());
    out.extend_from_slice(&16u16.to_le_bytes());
    out.extend_from_slice(b"data");
    out.extend_from_slice(&(pcm.len() as u32).to_le_bytes());
    out.extend_from_slice(pcm);
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn speech_is_clamped_and_shifted_to_the_original_timeline() {
        let data = br#"{"transcription":[{"offsets":{"from":-10,"to":350},"text":" Hey! "},
            {"offsets":{"from":340,"to":400},"text":"[BLANK_AUDIO]"},
            {"offsets":{"from":855,"to":1990},"text":" Wow "}]}"#;
        let result = parse(data, 600., 1.).unwrap();
        assert_eq!(result.len(), 2);
        assert_eq!(result[0].start, 600.);
        assert_eq!(result[0].end, 600.35);
        assert_eq!(result[1].end, 601.);
    }
    #[test]
    fn finite_wave_size_includes_header() {
        let wav = wav_header(&[1; 200]);
        assert_eq!(wav.len(), 244);
        assert_eq!(&wav[4..8], &236u32.to_le_bytes());
        assert_eq!(&wav[40..44], &200u32.to_le_bytes());
    }
}
