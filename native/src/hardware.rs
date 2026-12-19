//! Probe the installed driver with the same options used for export. Listing
//! encoders tells us only how FFmpeg was built, not what the user's GPU can do.
use crate::job::{self, Job};
use crate::media::Tools;
use crate::model::Hardware;
use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::process::Command;

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Capabilities {
    pub probes: Vec<Probe>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Probe {
    pub encoder: String,
    pub working: bool,
    pub detail: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Codec {
    H264,
    Hevc,
}

impl Codec {
    pub fn cpu(self) -> &'static str {
        match self {
            Self::H264 => "libx264",
            Self::Hevc => "libx265",
        }
    }
    pub fn name(self, gpu: Hardware) -> &'static str {
        match (self, gpu) {
            (Self::H264, Hardware::Amf) => "h264_amf",
            (Self::Hevc, Hardware::Amf) => "hevc_amf",
            (Self::H264, Hardware::Nvenc) => "h264_nvenc",
            (Self::Hevc, Hardware::Nvenc) => "hevc_nvenc",
            (Self::H264, Hardware::Qsv) => "h264_qsv",
            (Self::Hevc, Hardware::Qsv) => "hevc_qsv",
            _ => self.cpu(),
        }
    }
}

pub fn encode_args(cmd: &mut Command, codec: Codec, hw: Hardware, quality: u8) {
    let qp = quality.clamp(12, 36).to_string();
    cmd.args(["-c:v", codec.name(hw)]);
    match hw {
        Hardware::Amf => {
            cmd.args([
                "-usage",
                "transcoding",
                "-quality",
                "balanced",
                "-rc",
                "cqp",
                "-qp_i",
                &qp,
                "-qp_p",
                &qp,
                "-pix_fmt",
                "nv12",
            ]);
        }
        Hardware::Nvenc => {
            cmd.args([
                "-preset", "p4", "-rc", "vbr", "-cq", &qp, "-b:v", "0", "-pix_fmt", "yuv420p",
            ]);
        }
        Hardware::Qsv => {
            cmd.args([
                "-preset",
                "medium",
                "-global_quality",
                &qp,
                "-pix_fmt",
                "nv12",
            ]);
        }
        _ => {
            cmd.args([
                "-preset", "veryfast", "-crf", &qp, "-pix_fmt", "yuv420p", "-threads", "4",
            ]);
            if codec == Codec::Hevc {
                cmd.args(["-x265-params", "pools=4:frame-threads=2:log-level=error"]);
            }
        }
    }
}

const BACKENDS: [Hardware; 3] = [Hardware::Amf, Hardware::Nvenc, Hardware::Qsv];

impl Capabilities {
    pub fn probe(tools: &Tools, job: &Job) -> Result<Self> {
        let mut probes = Vec::new();
        let mut list = tools.ff();
        let bytes = job::capture(list.arg("-encoders"), &job.stop, 15, 2 << 20)?;
        let listing = String::from_utf8_lossy(&bytes);
        for hw in BACKENDS {
            for codec in [Codec::H264, Codec::Hevc] {
                job.check()?;
                let name = codec.name(hw);
                job.progress(probes.len() as f32 / 6., &format!("Testing {name}"));
                let listed = listing
                    .lines()
                    .any(|line| line.split_whitespace().nth(1) == Some(name));
                let detail = if listed {
                    let mut cmd = tools.ff();
                    cmd.args([
                        "-f",
                        "lavfi",
                        "-i",
                        "color=black:size=1280x720:rate=30",
                        "-frames:v",
                        "3",
                        "-an",
                    ]);
                    encode_args(&mut cmd, codec, hw, 20);
                    job::run(cmd.args(["-f", "null", "-"]), &job.stop, 15)
                        .err()
                        .map(|e| e.to_string())
                        .unwrap_or_default()
                } else {
                    "Missing from this FFmpeg build".to_string()
                };
                job.check()?;
                probes.push(Probe {
                    encoder: name.to_string(),
                    working: detail.is_empty(),
                    detail,
                });
            }
        }
        job.progress(1., "Encoder test complete");
        Ok(Self { probes })
    }

    pub fn working(&self, codec: Codec, gpu: Hardware) -> bool {
        gpu == Hardware::Cpu
            || self
                .probes
                .iter()
                .any(|p| p.encoder == codec.name(gpu) && p.working)
    }

    pub fn choose(&self, codec: Codec, preference: Hardware) -> Hardware {
        if preference == Hardware::Auto {
            BACKENDS
                .into_iter()
                .find(|&gpu| self.working(codec, gpu))
                .unwrap_or(Hardware::Cpu)
        } else if self.working(codec, preference) {
            preference
        } else {
            Hardware::Cpu
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn amd_is_selected_per_codec_and_explicit_choices_are_respected() {
        let report = Capabilities {
            probes: vec![
                Probe {
                    encoder: "h264_amf".into(),
                    working: true,
                    detail: String::new(),
                },
                Probe {
                    encoder: "hevc_amf".into(),
                    working: false,
                    detail: "unsupported".into(),
                },
                Probe {
                    encoder: "hevc_nvenc".into(),
                    working: true,
                    detail: String::new(),
                },
            ],
        };
        assert_eq!(report.choose(Codec::H264, Hardware::Auto), Hardware::Amf);
        assert_eq!(report.choose(Codec::Hevc, Hardware::Auto), Hardware::Nvenc);
        assert_eq!(report.choose(Codec::Hevc, Hardware::Amf), Hardware::Cpu);
        assert_eq!(report.choose(Codec::H264, Hardware::Cpu), Hardware::Cpu);
        assert_eq!(report.choose(Codec::H264, Hardware::Qsv), Hardware::Cpu);
    }
    #[test]
    fn amf_uses_its_own_rate_control_for_both_codecs() {
        for codec in [Codec::H264, Codec::Hevc] {
            let mut cmd = Command::new("ffmpeg");
            encode_args(&mut cmd, codec, Hardware::Amf, 21);
            let args: Vec<_> = cmd.get_args().map(|a| a.to_string_lossy()).collect();
            assert!(args.iter().any(|s| s == codec.name(Hardware::Amf)));
            assert!(args.windows(2).any(|pair| pair == ["-rc", "cqp"]));
            assert!(args.windows(2).any(|pair| pair == ["-qp_i", "21"]));
            assert!(!args.iter().any(|a| a == "-cq" || a == "-crf"));
        }
    }
}
