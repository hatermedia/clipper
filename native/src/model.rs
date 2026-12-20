use anyhow::{Result, ensure};
use clap::ValueEnum;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use time::{OffsetDateTime, format_description::well_known::Rfc3339};

pub fn now() -> String {
    OffsetDateTime::now_utc()
        .format(&Rfc3339)
        .unwrap_or_default()
}

pub fn label(path: &Path) -> String {
    path.file_name()
        .unwrap_or(path.as_os_str())
        .to_string_lossy()
        .into_owned()
}

pub fn clock(seconds: f64) -> String {
    let s = seconds.max(0.).floor() as u64;
    if s >= 3600 {
        format!("{}:{:02}:{:02}", s / 3600, (s / 60) % 60, s % 60)
    } else {
        format!("{:02}:{:02}", s / 60, s % 60)
    }
}

macro_rules! choices {
    ($name:ident, $first:ident => $label:literal, $($choice:ident => $text:literal),+ $(,)?) => {
        #[derive(Debug, Default, Clone, Copy, Eq, PartialEq, Hash, Serialize, Deserialize, ValueEnum)]
        #[serde(rename_all = "kebab-case")]
        pub enum $name {
            #[default]
            $first, $($choice),+
        }
        impl $name {
            pub const ALL: &'static [Self] = &[Self::$first, $(Self::$choice),+];
            pub fn label(self) -> &'static str {
                match self {
                    Self::$first => $label,
                    $(Self::$choice => $text),+
                }
            }
        }
    }
}

choices!(Mode, Signals => "Quick scan", Director => "AI director", Server => "Local server");
choices!(Vision, Qwen => "Qwen3.5 4B", Compact => "Qwen3.5 2B", Large => "Qwen3.5 9B", Lite => "LFM3-Omni 2B", Standard => "MiniCPM-o 4.5", Gemma => "Gemma 4 12B");
choices!(Speech, Small => "Small multilingual", English => "Base English");
choices!(Compute, Auto => "Automatic", Vulkan => "Vulkan", Cuda => "NVIDIA CUDA", Cpu => "CPU");
choices!(Hardware, Auto => "Automatic", Amf => "AMD AMF", Nvenc => "NVIDIA NVENC", Qsv => "Intel Quick Sync", Cpu => "CPU");
choices!(Format, Copy => "Lossless cut", H264 => "H.264 MP4", Hevc => "HEVC MP4", Vertical => "Vertical / Shorts", VerticalHevc => "Vertical HEVC", Square => "Square", Landscape => "Landscape");
choices!(Framing, Action => "Follow action", Center => "Center crop", Fit => "Fit full frame", Left => "Left focus", Right => "Right focus");

impl Format {
    pub fn dimensions(self) -> Option<(u32, u32)> {
        match self {
            Self::Vertical | Self::VerticalHevc => Some((1080, 1920)),
            Self::Square => Some((1080, 1080)),
            Self::Landscape => Some((1920, 1080)),
            _ => None,
        }
    }
    pub fn description(self) -> &'static str {
        match self {
            Self::Copy => "Original streams. Cuts can start on an earlier keyframe.",
            Self::H264 => "Source size, precise cuts, H.264 + AAC.",
            Self::Hevc => "Source size, precise cuts, HEVC + AAC.",
            Self::Vertical => "9:16, 1080 x 1920, H.264 + AAC.",
            Self::VerticalHevc => "9:16, 1080 x 1920, HEVC + AAC.",
            Self::Square => "1:1, 1080 x 1080, H.264 + AAC.",
            Self::Landscape => "16:9, 1920 x 1080, H.264 + AAC.",
        }
    }
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(default)]
pub struct Detection {
    pub mode: Mode,
    pub model: Vision,
    pub compute: Compute,
    pub server: String,
    pub server_model: String,
    pub sensitivity: u8,
    pub before: f64,
    pub after: f64,
    pub limit: usize,
    pub recursive: bool,
    pub low_power: bool,
    pub game_guard: bool,
    pub transcribe: bool,
    pub speech: Speech,
    pub language: String,
    pub ears: bool,
    pub focus: String,
    pub track: usize,
    pub thorough: bool,
}

impl Default for Detection {
    fn default() -> Self {
        Self {
            mode: Mode::Signals,
            model: Vision::Qwen,
            compute: Compute::Auto,
            server: "http://127.0.0.1:1234".into(),
            server_model: String::new(),
            sensitivity: 50,
            before: 8.,
            after: 5.,
            limit: 12,
            recursive: false,
            low_power: false,
            game_guard: true,
            transcribe: false,
            speech: Speech::Small,
            language: "en".to_string(),
            ears: false,
            focus: String::new(),
            track: 0,
            thorough: false,
        }
    }
}

impl Detection {
    pub fn valid_language(&self) -> bool {
        self.language == "auto"
            || ((2..=3).contains(&self.language.len())
                && self.language.bytes().all(|c| c.is_ascii_lowercase()))
    }

    pub fn validate(&self) -> Result<()> {
        crate::ai::loopback(&self.server)?;
        ensure!(
            self.server_model.len() <= 512 && !self.server_model.chars().any(char::is_control),
            "Choose a valid local model name"
        );
        ensure!(
            (1..=200).contains(&self.limit),
            "Choose between 1 and 200 highlights per file"
        );
        ensure!(
            self.sensitivity <= 100,
            "Sensitivity must be between 0 and 100"
        );
        ensure!(
            (0.0..=90.).contains(&self.before)
                && (0.0..=90.).contains(&self.after)
                && self.before + self.after >= 1.,
            "Set at least one second of padding and at most 90 per side"
        );
        ensure!(self.track < 32, "Audio track must be between 1 and 32");
        ensure!(
            self.valid_language(),
            "Use a language code like en, fr or auto"
        );
        if self.transcribe && self.speech == Speech::English {
            ensure!(
                self.language == "en",
                "Choose a multilingual speech model for other languages"
            );
        }
        ensure!(
            self.focus.chars().count() <= 240,
            "Shorten the search to 240 characters"
        );
        Ok(())
    }
    pub fn threads(&self) -> usize {
        if self.low_power {
            2
        } else {
            (std::thread::available_parallelism()
                .map(usize::from)
                .unwrap_or(4)
                / 2)
            .clamp(2, 8)
        }
    }
}

pub const NAME_TEMPLATE: &str = "{source}_{index}_{start}";

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(default)]
pub struct Export {
    pub folder: PathBuf,
    pub format: Format,
    pub hardware: Hardware,
    pub framing: Framing,
    pub template: String,
    pub quality: u8,
    pub subtitles: bool,
    pub mute: bool,
    /// One-based, like the track number in the UI and CLI. None retains
    /// every audio stream unless mute is set.
    pub audio_track: Option<u8>,
}

impl Default for Export {
    fn default() -> Self {
        Self {
            folder: PathBuf::new(),
            format: Format::Copy,
            hardware: Hardware::Auto,
            framing: Framing::Action,
            template: NAME_TEMPLATE.into(),
            quality: 20,
            subtitles: false,
            mute: false,
            audio_track: None,
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Media {
    pub duration: f64,
    /// Seconds to the first picture. Older reviews do not store this value.
    pub video_start: Option<f64>,
    /// Coded size. Rotation is applied by FFmpeg before preview and resizing.
    pub width: u32,
    pub height: u32,
    pub rotation_degrees: i16,
    /// The number of streams, or a lower bound when 0.9 supplied only has_audio.
    pub audio_tracks: usize,
    pub audio_tracks_known: bool,
    pub video_codec: String,
    pub size_bytes: u64,
    pub modified_ms: u64,
}

impl Media {
    pub(crate) fn needs_probe(&self) -> bool {
        !self.audio_tracks_known || self.video_start.is_none()
    }

    pub(crate) fn first_picture(&self) -> f64 {
        self.video_start.unwrap_or_default()
    }

    pub(crate) fn check_video_end(&self, end: f64) -> Result<()> {
        ensure!(
            end > self.first_picture(),
            "Extend the cut past the first video frame at {:.2} s.",
            self.first_picture()
        );
        Ok(())
    }

    pub fn oriented_size(&self) -> (u32, u32) {
        if self.rotation_degrees.rem_euclid(180) == 90 {
            (self.height, self.width)
        } else {
            (self.width, self.height)
        }
    }

    /// Unknown counts go through the same strict stream map as probed files.
    pub fn can_select_audio(&self, index: usize) -> bool {
        index < 32 && (!self.audio_tracks_known || index < self.audio_tracks)
    }
}

#[derive(Clone, Debug, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Line {
    pub start: f64,
    pub end: f64,
    pub text: String,
}

/// The bounds before the first edit. Camera samples remain relative to
/// this start, so repeated trims never accumulate timing or rounding errors.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct ClipRange {
    pub start: f64,
    pub peak: f64,
    pub end: f64,
}

impl ClipRange {
    fn valid(self, duration: f64) -> bool {
        self.start.is_finite()
            && self.end.is_finite()
            && self.start >= 0.
            && self.end - self.start >= 0.1 - 1e-9
            && self.end <= duration + 0.02
            && (self.start..=self.end).contains(&self.peak)
    }
}

pub const MANUAL_ENGINE: &str = "Manual";

#[derive(Clone, Debug, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Clip {
    pub source: PathBuf,
    pub media: Media,
    pub start: f64,
    pub end: f64,
    pub peak: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub original_range: Option<ClipRange>,
    pub score: u8,
    pub reason: String,
    pub evidence: String,
    pub engine: String,
    pub audio: f32,
    pub motion: f32,
    pub focus_x: f32,
    pub focus_path: Vec<[f32; 2]>,
    pub transcript: Vec<Line>,
    pub keep: bool,
    pub note: String,
    pub tags: String,
    pub exports: Vec<PathBuf>,
}

impl Clip {
    pub fn duration(&self) -> f64 {
        self.end - self.start
    }

    pub fn range(&self) -> ClipRange {
        ClipRange {
            start: self.start,
            peak: self.peak,
            end: self.end,
        }
    }

    pub fn original(&self) -> ClipRange {
        self.original_range.unwrap_or_else(|| self.range())
    }

    /// Keep the event that earned the score and evidence inside a detected
    /// clip. A manual cut has no such constraint.
    pub fn check_range(&self, start: f64, end: f64) -> Result<()> {
        ensure!(
            start.is_finite()
                && start >= 0.
                && end.is_finite()
                && end <= self.media.duration + 0.02,
            "Choose times inside the recording."
        );
        ensure!(
            end - start >= 0.1 - 1e-9,
            "End must be at least 0.1 seconds after start."
        );
        self.media.check_video_end(end)?;
        let peak = self.original().peak;
        ensure!(
            self.engine == MANUAL_ENGINE || (start..=end).contains(&peak),
            "Include the detected peak at {peak:.2} s, or use New cut for a different moment."
        );
        Ok(())
    }

    pub fn set_range(&mut self, start: f64, end: f64) -> Result<()> {
        self.check_range(start, end)?;
        let original = self.original();
        self.start = start;
        self.end = end;
        self.peak = original.peak.clamp(start, end);
        self.original_range = (self.range() != original).then_some(original);
        Ok(())
    }

    pub fn visible_lines(&self) -> impl Iterator<Item = &Line> {
        self.transcript
            .iter()
            .filter(|l| l.end > self.start && l.start < self.end)
    }

    pub fn validate(&self) -> Result<()> {
        ensure!(
            (0.0..=self.media.duration).contains(&self.media.first_picture())
                && self.range().valid(self.media.duration)
                && self.original_range.is_none_or(|original| {
                    original.valid(self.media.duration)
                        && (self.engine == MANUAL_ENGINE || original.peak == self.peak)
                }),
            "Invalid time range for {}",
            label(&self.source)
        );
        Ok(())
    }
    pub fn matches(&self, text: &str) -> bool {
        if text.is_empty() {
            return true;
        }
        let words = format!(
            "{} {} {} {} {} {}",
            label(&self.source),
            self.reason,
            self.evidence,
            self.note,
            self.tags,
            self.visible_lines()
                .map(|l| l.text.as_str())
                .collect::<Vec<_>>()
                .join(" ")
        )
        .to_lowercase();
        text.split_whitespace()
            .all(|term| words.contains(&term.to_lowercase()))
    }
}

#[derive(Clone, Debug, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Scan {
    pub id: String,
    pub revision: u64,
    pub created: String,
    pub updated: String,
    pub imported: bool,
    pub backend: String,
    pub inputs: Vec<PathBuf>,
    pub settings: Detection,
    pub files: usize,
    pub clips: Vec<Clip>,
    pub warnings: Vec<String>,
    pub errors: Vec<String>,
}

impl Scan {
    pub fn kept(&self) -> usize {
        self.clips.iter().filter(|c| c.keep).count()
    }
    pub fn title(&self) -> String {
        self.inputs
            .first()
            .map(|p| label(p))
            .unwrap_or_else(|| "Untitled".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn shows_hours_and_bounds() {
        assert_eq!(clock(3665.9), "1:01:05");
        assert_eq!(clock(65.), "01:05");
        assert_eq!(clock(-1.), "00:00");
        assert!(
            Detection {
                after: f64::NAN,
                ..Default::default()
            }
            .validate()
            .is_err()
        );
    }
    #[test]
    fn search_matches_across_fields() {
        let c = Clip {
            tags: "rush".into(),
            note: "second round".into(),
            ..Default::default()
        };
        assert!(c.matches("Rush ROUND"));
        assert!(!c.matches("rush overtime"));
    }

    #[test]
    fn trim_retains_the_detected_peak_and_can_restore_transcript_context() {
        let mut clip = Clip {
            start: 2.,
            peak: 5.,
            end: 8.,
            media: Media {
                duration: 12.,
                ..Default::default()
            },
            transcript: vec![Line {
                start: 2.,
                end: 3.,
                text: "early".into(),
            }],
            ..Default::default()
        };
        let original = clip.range();
        for (start, end) in [
            (1., 4.),
            (6., 8.),
            (5., 5.01),
            (-1., 6.),
            (5., 20.),
            (f64::NAN, 6.),
        ] {
            assert!(clip.set_range(start, end).is_err());
            assert_eq!(clip.range(), original);
            assert!(clip.original_range.is_none());
        }
        clip.set_range(3., 7.).unwrap();
        assert!(!clip.matches("early"));
        clip.set_range(4., 8.).unwrap();
        assert_eq!(clip.original(), original);
        let mut saved: Clip = serde_json::from_str(&serde_json::to_string(&clip).unwrap()).unwrap();
        let range = saved.original();
        saved.set_range(range.start, range.end).unwrap();
        assert!(saved.original_range.is_none() && saved.matches("early"));
        assert_eq!(saved.range(), original);
        saved.engine = MANUAL_ENGINE.into();
        saved.set_range(8., 8.1).unwrap();
        assert!(saved.validate().is_ok());
        assert_eq!(saved.peak, 8.);
        saved.set_range(2., 8.).unwrap();
        assert_eq!(saved.range(), original);
        assert!(saved.original_range.is_none());
    }
}
