//! Pinned media, model and runtime downloads. Setup is the only operation
//! that contacts distribution servers. Scanning never triggers a download.
use crate::{
    ai::Launch,
    job::{self, Job},
    model::{Compute, Detection, Mode, Speech, Vision},
    storage::Profile,
};
use anyhow::{Context, Result, bail, ensure};
use reqwest::{Client, StatusCode, header};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs::{self, File},
    io::{Read, Write},
    path::{Path, PathBuf},
    sync::{LazyLock, Mutex},
    time::{Duration, SystemTime},
};

#[derive(Debug, Clone, Copy)]
struct Asset {
    name: &'static str,
    url: &'static str,
    size: u64,
    sha: &'static str,
}

const fn file(name: &'static str, url: &'static str, size: u64, sha: &'static str) -> Asset {
    Asset {
        name,
        url,
        size,
        sha,
    }
}

macro_rules! llama {
    ($suffix:literal) => {
        concat!(
            "https://github.com/ggml-org/llama.cpp/releases/download/b12776/",
            $suffix
        )
    };
}
macro_rules! whisper {
    ($suffix:literal) => {concat!("https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/",$suffix)};
}
macro_rules! qwen {
    ($suffix:literal) => {concat!("https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/e87f176479d0855a907a41277aca2f8ee7a09523/",$suffix)};
}
macro_rules! minicpm {
    ($suffix:literal) => {concat!("https://huggingface.co/openbmb/MiniCPM-o-4_5-gguf/resolve/47eeee5b877167846601d816a192f9a2ee62fc25/",$suffix)};
}
macro_rules! ollama {
    ($model:literal, $sha:literal, $name:literal, $size:literal) => {
        file(
            $name,
            concat!(
                "https://registry.ollama.ai/v2/library/",
                $model,
                "/blobs/sha256-",
                $sha
            ),
            $size,
            $sha,
        )
    };
}

const FFMPEG: &[Asset] = &[file(
    "ffmpeg-9.1-essentials_build.zip",
    "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
    119_467_219,
    "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd",
)];
const VULKAN: &[Asset] = &[file(
    "vulkan.zip",
    llama!("llama-b12776-bin-win-vulkan-x64.zip"),
    39_159_731,
    "2202593e579709ed5a30d34604b4e75214cea4bef8d9449b64ef78848c3b52e5",
)];
const CUDA: &[Asset] = &[
    file(
        "cuda.zip",
        llama!("llama-b12776-bin-win-cuda-12.4-x64.zip"),
        357_982_680,
        "661637cfc6d75f63fd8bc9e837c70a2221a62eb1c91dea91088681ab878c238e",
    ),
    file(
        "cudart.zip",
        llama!("cudart-llama-bin-win-cuda-12.4-x64.zip"),
        391_443_627,
        "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6",
    ),
];
const CPU: &[Asset] = &[file(
    "cpu.zip",
    llama!("llama-b12776-bin-win-cpu-x64.zip"),
    25_287_912,
    "bba23437a597b7b346acb87dbac2e5452c7b188cec67ca6315bec513a067ace8",
)];
const WHISPER: &[Asset] = &[file(
    "whisper.zip",
    "https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip",
    9_168_428,
    "ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b",
)];
const BASE_EN: &[Asset] = &[file(
    "model.bin",
    whisper!("ggml-base.en-q5_1.bin"),
    59_721_011,
    "4baf70dd0d7c4247ba2b81fafd9c01005ac77c2f9ef064e00dcf195d0e2fdd2f",
)];
const SMALL: &[Asset] = &[file(
    "model.bin",
    whisper!("ggml-small-q5_1.bin"),
    190_085_487,
    "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb",
)];
const LFM3: &[Asset] = &[
    ollama!(
        "lfm3-omni",
        "9f8d30e9d4fd7a9349d586e077988229b3ca0a0e4ad730897563d1eccc9893e2",
        "model.gguf",
        1_099_630_080
    ),
    ollama!(
        "lfm3-omni",
        "92907148363ed89f67c46a09264bf2635d4069a66ced26db75abd63370eddb7e",
        "mmproj.gguf",
        949_841_248
    ),
];
const QWEN: &[Asset] = &[
    file(
        "model.gguf",
        qwen!("Qwen3.5-4B-Q4_K_M.gguf"),
        2_740_937_888,
        "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4",
    ),
    file(
        "vision.gguf",
        qwen!("mmproj-F16.gguf"),
        672_423_616,
        "cd88edcf8d031894960bb0c9c5b9b7e1fea6ebee02b9f7ce925a00d12891f864",
    ),
];
const COMPACT: &[Asset] = &[
    file(
        "model.gguf",
        "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf",
        1_280_835_840,
        "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223",
    ),
    file(
        "vision.gguf",
        "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/mmproj-F16.gguf",
        668_227_264,
        "7035e9cb8d7c6a9681d07eef9a364783e86ea4cd73faab2eabb4f43a101830c7",
    ),
];
const LARGE: &[Asset] = &[
    file(
        "model.gguf",
        "https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/resolve/3885219b6810b007914f3a7950a8d1b469d598a5/Qwen3.5-9B-Q4_K_M.gguf",
        5_680_522_464,
        "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8",
    ),
    file(
        "vision.gguf",
        "https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/resolve/3885219b6810b007914f3a7950a8d1b469d598a5/mmproj-F16.gguf",
        918_166_080,
        "f70dc3509053962b0d0d3ee8a7eacebf5d60aa560cad78254ae8698516ae029f",
    ),
];
const MINICPM: &[Asset] = &[
    file(
        "model.gguf",
        minicpm!("MiniCPM-o-4_5-Q4_K_M.gguf"),
        5_026_714_400,
        "1237a97ee081b8abebc47aa7dad565701e8f5f904cdc92f6723ac4281bbc0932",
    ),
    file(
        "vision.gguf",
        minicpm!("vision/MiniCPM-o-4_5-vision-F16.gguf"),
        1_095_113_184,
        "1453678cc4e4fe18de241952962e234f265cb8dda780773526103ab8ba82f421",
    ),
];
const GEMMA: &[Asset] = &[
    ollama!(
        "gemma4",
        "bb722270d54346adc198f213851dbe0207e87c3ecf2a0aff4d92262726215391",
        "model.gguf",
        7_381_383_680
    ),
    ollama!(
        "gemma4",
        "0cb0cd0a5c499d92942caa22fe5abb98f6e8874868d590e2b094ece4ac8e6d28",
        "mmproj.gguf",
        175_115_616
    ),
];

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Package {
    Ffmpeg,
    Runtime(Compute),
    Model(Vision),
    Whisper,
    Speech(Speech),
}

#[derive(Clone, Debug, Serialize)]
pub struct Status {
    pub id: &'static str,
    pub name: String,
    pub bytes: u64,
    pub installed: bool,
    pub shared: bool,
    pub license: &'static str,
    pub terms: &'static str,
    pub source: &'static str,
}

pub fn size(bytes: u64) -> String {
    if bytes >= 1_000_000_000 {
        format!("{:.2} GB", bytes as f64 / 1e9)
    } else {
        format!("{:.1} MB", bytes as f64 / 1e6)
    }
}

impl Package {
    fn files(self) -> &'static [Asset] {
        match self {
            Self::Ffmpeg => FFMPEG,
            Self::Runtime(Compute::Auto | Compute::Vulkan) => VULKAN,
            Self::Runtime(Compute::Cuda) => CUDA,
            Self::Runtime(Compute::Cpu) => CPU,
            Self::Model(Vision::Lite) => LFM3,
            Self::Model(Vision::Qwen) => QWEN,
            Self::Model(Vision::Compact) => COMPACT,
            Self::Model(Vision::Large) => LARGE,
            Self::Model(Vision::Standard) => MINICPM,
            Self::Model(Vision::Gemma) => GEMMA,
            Self::Whisper => WHISPER,
            Self::Speech(Speech::English) => BASE_EN,
            Self::Speech(Speech::Small) => SMALL,
        }
    }
    fn id(self) -> &'static str {
        match self {
            Self::Ffmpeg => "ffmpeg-9.1",
            Self::Runtime(Compute::Auto | Compute::Vulkan) => "llama-b12776-vulkan",
            Self::Runtime(Compute::Cuda) => "llama-b12776-cuda",
            Self::Runtime(Compute::Cpu) => "llama-b12776-cpu",
            Self::Model(Vision::Lite) => "lfm3-omni-2b",
            Self::Model(Vision::Qwen) => "qwen3.5-4b",
            Self::Model(Vision::Compact) => "qwen3.5-2b",
            Self::Model(Vision::Large) => "qwen3.5-9b",
            Self::Model(Vision::Standard) => "minicpm-o-4.5",
            Self::Model(Vision::Gemma) => "gemma4-12b",
            Self::Whisper => "whisper-b5907",
            Self::Speech(Speech::English) => "whisper-base.en-q5_1",
            Self::Speech(Speech::Small) => "whisper-small-q5_1",
        }
    }
    fn terms(self) -> (&'static str, &'static str) {
        match self {
            Self::Ffmpeg => (
                "GPL-3.0",
                "https://github.com/GyanD/codexffmpeg/releases/tag/9.1",
            ),
            Self::Model(Vision::Lite) => (
                "LFM Open License v1.0",
                "https://huggingface.co/LiquidAI/LFM3-Omni-2B/blob/481be81f08f3a8f6bec402b3f413a8f07fa9f660/LICENSE",
            ),
            Self::Model(Vision::Gemma) => (
                "Apache-2.0",
                "https://ai.google.dev/gemma/docs/gemma_4_license",
            ),
            Self::Model(Vision::Standard) => (
                "Apache-2.0",
                "https://huggingface.co/openbmb/MiniCPM-o-4_5-gguf",
            ),
            Self::Model(Vision::Qwen) => (
                "Apache-2.0",
                "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF",
            ),
            Self::Model(Vision::Compact) => (
                "Apache-2.0",
                "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF",
            ),
            Self::Model(Vision::Large) => (
                "Apache-2.0",
                "https://huggingface.co/unsloth/Qwen3.5-9B-GGUF",
            ),
            Self::Runtime(Compute::Cuda) => (
                "MIT + NVIDIA CUDA terms",
                "https://docs.nvidia.com/cuda/eula/index.html",
            ),
            Self::Runtime(_) => ("MIT", "https://github.com/ggml-org/llama.cpp"),
            Self::Whisper => ("MIT", "https://github.com/ggml-org/whisper.cpp"),
            Self::Speech(_) => ("MIT", "https://github.com/openai/whisper"),
        }
    }
    fn name(self) -> String {
        match self {
            Self::Ffmpeg => "FFmpeg 9.1 and ffprobe".to_owned(),
            Self::Runtime(c) => format!("llama.cpp ({})", c.label()),
            Self::Model(v) => v.label().to_owned(),
            Self::Whisper => "whisper.cpp".to_owned(),
            Self::Speech(s) => format!("Whisper {}", s.label()),
        }
    }
    fn executable(self) -> Option<&'static str> {
        match self {
            Self::Ffmpeg => Some("ffmpeg.exe"),
            Self::Runtime(_) => Some("llama-server.exe"),
            Self::Whisper => Some("whisper-cli.exe"),
            _ => None,
        }
    }
    fn folder(self, profile: &Profile) -> PathBuf {
        let folder = if self.executable().is_some() {
            "runtime"
        } else {
            "models"
        };
        profile.root.join(folder).join(self.id())
    }
    fn shared(self, profile: &Profile) -> Option<PathBuf> {
        let root = profile.shared.as_ref()?;
        match self {
            Self::Model(_) => Some(root.join("ai-models").join(self.id())),
            Self::Runtime(Compute::Cuda) => Some(root.join("ai-runtime/llama-b12776")),
            _ => None,
        }
    }
    fn complete(self, base: &Path) -> bool {
        if self == Self::Ffmpeg {
            return base.join("ffmpeg.exe").is_file() && base.join("ffprobe.exe").is_file();
        }
        if let Some(exe) = self.executable() {
            if !base.join(exe).is_file() || !base.join("ggml.dll").is_file() {
                return false;
            }
            let required: &[&str] = match self {
                Self::Whisper => &["whisper.dll"],
                Self::Runtime(Compute::Cuda) => &[
                    "llama-server-impl.dll",
                    "ggml-cuda.dll",
                    "cudart64_12.dll",
                    "cublas64_12.dll",
                    "cublasLt64_12.dll",
                ],
                Self::Runtime(Compute::Cpu) => &["llama-server-impl.dll", "ggml-cpu-x64.dll"],
                _ => &["llama-server-impl.dll", "ggml-vulkan.dll"],
            };
            return required.iter().all(|file| base.join(file).is_file());
        }
        self.files().iter().all(|f| {
            base.join(f.name)
                .metadata()
                .is_ok_and(|m| m.is_file() && m.len() == f.size)
        })
    }
    fn installed(self, profile: &Profile) -> Option<PathBuf> {
        let native = self.folder(profile);
        if self.complete(&native) {
            return Some(native);
        }
        self.shared(profile).filter(|path| self.complete(path))
    }
    pub fn status(self, profile: &Profile) -> Status {
        let location = self.installed(profile);
        let (license, terms) = self.terms();
        Status {
            id: self.id(),
            name: self.name(),
            bytes: self.files().iter().map(|a| a.size).sum(),
            installed: location.is_some(),
            shared: location.is_some_and(|p| p != self.folder(profile)),
            license,
            terms,
            source: self.files()[0].url.split('/').nth(2).unwrap_or_default(),
        }
    }
    pub fn verify(self, profile: &Profile, job: &Job) -> Result<PathBuf> {
        let dir = self
            .installed(profile)
            .with_context(|| format!("{} is missing. Run setup first.", self.name()))?;
        if self.executable().is_some() {
            verify_runtime(self, &dir, job)?;
        } else {
            for (i, f) in self.files().iter().enumerate() {
                verify(&dir.join(f.name), f.sha, &job.item(i, self.files().len()))?;
            }
        }
        Ok(dir)
    }
}

pub fn all(profile: &Profile) -> Vec<Status> {
    packages().map(|p| p.status(profile)).collect()
}

pub fn packages() -> impl Iterator<Item = Package> {
    let runtimes = [Compute::Vulkan, Compute::Cuda, Compute::Cpu]
        .into_iter()
        .map(Package::Runtime);
    runtimes
        .chain([Package::Ffmpeg])
        .chain(Vision::ALL.iter().copied().map(Package::Model))
        .chain([Package::Whisper])
        .chain(Speech::ALL.iter().copied().map(Package::Speech))
}

pub fn backend(profile: &Profile, requested: Compute) -> Compute {
    choose_backend(requested, |kind| {
        Package::Runtime(kind).installed(profile).is_some()
    })
}

pub fn choose_backend(requested: Compute, installed: impl Fn(Compute) -> bool) -> Compute {
    if requested != Compute::Auto {
        return requested;
    }
    [Compute::Cuda, Compute::Vulkan, Compute::Cpu]
        .into_iter()
        .find(|&kind| installed(kind))
        .unwrap_or(Compute::Vulkan)
}

pub fn required(profile: &Profile, settings: &Detection) -> Vec<Package> {
    dependencies(settings, backend(profile, settings.compute))
}

/// Resolve the same selection in the workbench from an in-memory snapshot.
/// A scan always checks the actual files again before loading a component.
pub fn dependencies(settings: &Detection, backend: Compute) -> Vec<Package> {
    let mut packages = Vec::new();
    if settings.mode == Mode::Director || settings.ears {
        packages.push(Package::Runtime(backend));
        if settings.mode == Mode::Director {
            packages.push(Package::Model(settings.model));
        }
        if settings.ears && !packages.contains(&Package::Model(Vision::Lite)) {
            packages.push(Package::Model(Vision::Lite));
        }
    }
    if settings.transcribe {
        packages.extend([Package::Whisper, Package::Speech(settings.speech)]);
    }
    packages
}

pub fn launch(
    profile: &Profile,
    settings: &Detection,
    vision: Vision,
    job: &Job,
) -> Result<Launch> {
    let compute = backend(profile, settings.compute);
    let runtime = Package::Runtime(compute).verify(profile, &job.part(0., 0.2))?;
    let model = Package::Model(vision);
    let dir = model.verify(profile, &job.part(0.2, 1.))?;
    Ok(Launch {
        exe: runtime.join("llama-server.exe"),
        weights: dir.join(model.files()[0].name),
        projector: dir.join(model.files()[1].name),
        vision,
        compute,
        threads: settings.threads(),
    })
}

pub fn speech(profile: &Profile, choice: Speech, job: &Job) -> Result<(PathBuf, PathBuf)> {
    Ok((
        Package::Whisper
            .verify(profile, &job.part(0., 0.1))?
            .join("whisper-cli.exe"),
        Package::Speech(choice)
            .verify(profile, &job.part(0.1, 1.))?
            .join("model.bin"),
    ))
}

// Check a model once per process. A changed path, size or modification time
// invalidates the cache. No unverified data is marked as ready.
type Stamp = (PathBuf, u64, SystemTime, String);
static VERIFIED: LazyLock<Mutex<HashSet<Stamp>>> = LazyLock::new(|| Mutex::new(HashSet::new()));

fn verify(path: &Path, expected: &str, job: &Job) -> Result<()> {
    job.check()?;
    let mut reader = File::open(path).with_context(|| format!("Open {}", path.display()))?;
    let meta = reader.metadata()?;
    let stamp = (
        path.to_owned(),
        meta.len(),
        meta.modified()?,
        expected.to_owned(),
    );
    if VERIFIED
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .contains(&stamp)
    {
        return Ok(());
    }
    let mut sha = Sha256::new();
    let mut buf = vec![0; 1 << 20];
    let mut done = 0;
    let name = crate::model::label(path);
    let status = format!("Checking {name}");
    loop {
        job.check()?;
        let n = reader.read(&mut buf)?;
        if n == 0 {
            break;
        }
        sha.update(&buf[..n]);
        done += n as u64;
        if done % (8 << 20) == 0 {
            job.progress(done as f32 / meta.len().max(1) as f32, &status);
        }
    }
    ensure!(
        done == meta.len() && format!("{:x}", sha.finalize()) == expected,
        "SHA-256 mismatch for {name}. Run setup to download a verified copy."
    );
    VERIFIED
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .insert(stamp);
    job.progress(1., &status);
    Ok(())
}

fn runtime_files(pkg: Package) -> Vec<(&'static str, &'static str)> {
    let group = match pkg {
        Package::Ffmpeg => {
            // Share both binary pins with the installed edition's verifier.
            let manifest = include_str!("../../packaging/FFMPEG_SOURCE_MANIFEST.txt");
            return ["ffmpeg.exe", "ffprobe.exe"]
                .into_iter()
                .filter_map(|name| {
                    let marker = format!("{name} SHA-256:");
                    let hash = manifest
                        .split_once(&marker)?
                        .1
                        .trim_start()
                        .lines()
                        .next()?;
                    Some((name, hash.trim()))
                })
                .collect();
        }
        Package::Whisper => "whisper",
        Package::Runtime(Compute::Cuda) => "cuda",
        Package::Runtime(Compute::Cpu) => "cpu",
        Package::Runtime(_) => "vulkan",
        _ => return Vec::new(),
    };
    // Generated from the pinned ZIPs by maintenance/runtime_hashes.py.
    include_str!("../runtime.sha256")
        .lines()
        .filter_map(|entry| {
            let (kind, file) = entry.split_once(' ')?;
            if kind == group || (kind == "llama" && group != "whisper") {
                file.split_once(' ')
            } else {
                None
            }
        })
        .collect()
}

fn verify_runtime(pkg: Package, dir: &Path, job: &Job) -> Result<()> {
    let files = runtime_files(pkg);
    ensure!(!files.is_empty(), "No verification data for {}", pkg.name());
    if pkg == Package::Ffmpeg {
        ensure!(files.len() == 2, "Missing FFmpeg verification data");
    }
    // ggml enumerates available backend plug-ins at startup. Refuse extra
    // backends, including stale CPU variants left by a different release.
    for entry in fs::read_dir(dir)? {
        let name = entry?.file_name().to_string_lossy().to_ascii_lowercase();
        if name.starts_with("ggml") && name.ends_with(".dll") {
            ensure!(
                files
                    .iter()
                    .any(|(file, _)| file.eq_ignore_ascii_case(&name)),
                "Unexpected backend {name}. Run model setup to repair the runtime."
            );
        }
    }
    for (i, (file, sha)) in files.iter().enumerate() {
        let path = dir.join(file);
        ensure!(!path.is_symlink(), "Unexpected link for {file}");
        verify(&path, &sha.to_ascii_lowercase(), &job.item(i, files.len()))?;
    }
    Ok(())
}

pub fn setup(profile: &Profile, packages: &[Package], job: &Job) -> Result<()> {
    job.check()?;
    ensure!(!packages.is_empty(), "This scan mode needs no downloads");
    ensure!(
        cfg!(all(windows, target_arch = "x86_64")),
        "Automatic setup requires Windows x64. On other platforms, install FFmpeg and use Quick scan or a local vision server."
    );
    let cache = profile.root.join("downloads");
    fs::create_dir_all(&cache)?;
    let lock = File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .open(cache.join("setup.lock"))?;
    lock.try_lock()
        .context("Another window is already installing components")?;
    let client = Client::builder()
        .user_agent(concat!("Clipper/", env!("CARGO_PKG_VERSION")))
        .https_only(true)
        .connect_timeout(Duration::from_secs(20))
        .read_timeout(Duration::from_secs(90))
        .timeout(Duration::from_secs(6 * 3600))
        .build()?;
    let runtime = job::runtime()?;
    for (index, &package) in packages.iter().enumerate() {
        let part = job.item(index, packages.len());
        part.progress(0., &format!("Checking {}", package.name()));
        if package.verify(profile, &part.part(0., 0.05)).is_ok() {
            continue;
        }
        part.check()?;
        install(
            package,
            profile,
            &cache,
            &client,
            &runtime,
            &part.part(0.05, 1.),
        )?;
    }
    job.progress(1., "Setup complete");
    Ok(())
}

fn install(
    package: Package,
    profile: &Profile,
    cache: &Path,
    client: &Client,
    runtime: &tokio::runtime::Runtime,
    job: &Job,
) -> Result<()> {
    let dest = package.folder(profile);
    let parent = dest.parent().context("Missing model directory")?;
    fs::create_dir_all(parent)?;
    let staging = tempfile::Builder::new()
        .prefix(".clipper-stage-")
        .tempdir_in(parent)?;
    let mut parts = Vec::new();
    let mut names = HashSet::new();
    let files_job = job.part(0., 0.96);
    for (i, &asset) in package.files().iter().enumerate() {
        let part = files_job.item(i, package.files().len());
        let path = job::wait(
            runtime,
            &part.stop,
            download(client, asset, cache, &package.name(), &part.part(0., 0.88)),
        )?;
        if let Some(exe) = package.executable() {
            unpack(&path, staging.path(), exe, &mut names, &part.part(0.88, 1.))?;
        } else {
            let dest = staging.path().join(asset.name);
            // Keep fully verified downloads if a subsequent file is cancelled.
            // Usually this adds no second multi-gigabyte disk allocation.
            if fs::hard_link(&path, &dest).is_err() {
                let mut input = File::open(&path)?;
                let mut output = File::create_new(&dest)?;
                copy_checked(&mut input, &mut output, asset.size, &part.part(0.88, 1.))?;
                output.sync_all()?;
            }
        }
        parts.push(path);
    }
    job.check()?;
    ensure!(
        package.complete(staging.path()),
        "The archive did not contain the expected {} files",
        package.name()
    );
    if package.executable().is_some() {
        verify_runtime(package, staging.path(), &job.part(0.96, 0.999))?;
    }
    job.check()?;
    // The old install stays in place until every file in the new one passes.
    // A failed switch restores the old folder instead of leaving a partial install.
    let old = if dest.try_exists()? {
        let name = format!(
            ".clipper-replaced-{}-{}",
            package.id(),
            time::OffsetDateTime::now_utc().unix_timestamp_nanos()
        );
        let backup = parent.join(name);
        fs::rename(&dest, &backup).context("Close other Clipper windows and try setup again")?;
        Some(backup)
    } else {
        None
    };
    if let Err(error) = fs::rename(staging.path(), &dest) {
        if let Some(ref backup) = old {
            fs::rename(backup, &dest).context("Could not restore previous install")?;
        }
        return Err(error).context("Could not finish model setup");
    }
    for item in parts {
        let _ = fs::remove_file(item);
    }
    if let Some(path) = old {
        job.progress(
            1.,
            &format!("Saved the old installation in {}", path.display()),
        );
    }
    Ok(())
}

async fn download(
    client: &Client,
    asset: Asset,
    cache: &Path,
    title: &str,
    job: &Job,
) -> Result<PathBuf> {
    let path = cache.join(format!("{}.part", asset.sha));
    ensure!(!path.is_symlink(), "Unexpected link in the download folder");
    let mut offset = match path.metadata() {
        Ok(meta) if meta.len() <= asset.size => meta.len(),
        Ok(_) => {
            fs::remove_file(&path)?;
            0
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => 0,
        Err(e) => return Err(e.into()),
    };
    job.check()?;
    if offset < asset.size {
        let mut req = client
            .get(asset.url)
            .header(header::ACCEPT_ENCODING, "identity");
        if offset > 0 {
            req = req.header(header::RANGE, format!("bytes={offset}-"));
        }
        job.progress(0., &format!("Connecting for {title}"));
        let mut response = req
            .send()
            .await
            .map_err(reqwest::Error::without_url)
            .with_context(|| format!("Could not download {title}"))?;
        let status = response.status();
        if status == StatusCode::PARTIAL_CONTENT {
            let expected = format!("bytes {offset}-{}/{}", asset.size - 1, asset.size);
            ensure!(
                response
                    .headers()
                    .get(header::CONTENT_RANGE)
                    .and_then(|v| v.to_str().ok())
                    == Some(&expected),
                "The server returned the wrong download range. Retry setup."
            );
        } else if status == StatusCode::OK {
            offset = 0;
        } else {
            bail!("Download for {title} returned HTTP {status}. Retry setup.");
        }
        if let Some(n) = response.content_length() {
            ensure!(
                n == asset.size - offset,
                "Unexpected size from the download server for {title}"
            );
        }
        job.check()?;
        let mut out = File::options()
            .create(true)
            .write(true)
            .append(offset > 0)
            .truncate(offset == 0)
            .open(&path)?;
        let mut last = std::time::Instant::now();
        while offset < asset.size {
            job.check()?;
            let chunk = response
                .chunk()
                .await
                .map_err(reqwest::Error::without_url)?
                .context("Download interrupted. Run setup to resume.")?;
            let n = chunk.len();
            ensure!(
                n as u64 <= asset.size - offset,
                "Server sent too many bytes for {title}"
            );
            out.write_all(&chunk)
                .context("Check space in your Clipper data folder")?;
            offset += n as u64;
            if last.elapsed().as_millis() >= 100 {
                job.progress(
                    0.92 * offset as f32 / asset.size as f32,
                    &format!(
                        "Downloading {title} / {} of {}",
                        size(offset),
                        size(asset.size)
                    ),
                );
                last = std::time::Instant::now();
            }
        }
        out.sync_all()?;
    }
    if let Err(e) = verify(&path, asset.sha, &job.part(0.92, 1.)) {
        if !job.stop.cancelled() {
            let _ = fs::remove_file(&path);
        }
        return Err(e);
    }
    Ok(path)
}

fn archive_filename(path: &str, exe: &str) -> Result<Option<String>> {
    ensure!(
        !path.contains(['\\', ':'])
            && !path.starts_with('/')
            && !path.split('/').any(|c| matches!(c, "." | "..")),
        "Unsafe archive entry"
    );
    let name = path.rsplit('/').next().unwrap_or_default();
    let lower = name.to_ascii_lowercase();
    let allowed = if exe == "ffmpeg.exe" {
        matches!(lower.as_str(), "ffmpeg.exe" | "ffprobe.exe" | "license")
    } else {
        lower == exe || lower.ends_with(".dll") || lower.starts_with("license")
    };
    if !allowed {
        return Ok(None);
    }
    ensure!(
        name.bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'-' | b'_'))
            && !name.starts_with('.')
            && !name.ends_with('.'),
        "Unexpected runtime filename"
    );
    Ok(Some(name.to_owned()))
}

fn unpack(
    path: &Path,
    dest: &Path,
    exe: &str,
    names: &mut HashSet<String>,
    job: &Job,
) -> Result<()> {
    let mut zip = zip::ZipArchive::new(File::open(path)?)?;
    let count = zip.len();
    ensure!(count <= 2048, "Too many files in runtime archive");
    let mut total = 0u64;
    for i in 0..count {
        job.check()?;
        let mut item = zip.by_index(i)?;
        ensure!(
            item.enclosed_name().is_some() && !item.is_symlink(),
            "Unsafe runtime archive entry"
        );
        if item.is_dir() {
            continue;
        }
        let Some(name) = archive_filename(item.name(), exe)? else {
            continue;
        };
        ensure!(
            names.insert(name.to_lowercase()),
            "Duplicate runtime file: {name}"
        );
        let len = item.size();
        total = total.checked_add(len).context("Invalid archive size")?;
        ensure!(
            total < 2_000_000_000 && len < 1_000_000_000,
            "Runtime archive too large"
        );
        let mut output = File::create_new(dest.join(&name))?;
        copy_checked(&mut item, &mut output, len, &job.item(i, count))?;
    }
    Ok(())
}

fn copy_checked(
    input: &mut impl Read,
    output: &mut impl Write,
    size: u64,
    job: &Job,
) -> Result<()> {
    let mut buf = vec![0; 1 << 20];
    let mut done = 0;
    let mut last = std::time::Instant::now();
    loop {
        job.check()?;
        let n = input.read(&mut buf)?;
        if n == 0 {
            break;
        }
        ensure!(n as u64 <= size - done, "Unexpected file size");
        output.write_all(&buf[..n])?;
        done += n as u64;
        // A compressed stream may return just a few bytes per read. Reporting
        // every chunk can flood a GUI event queue or saturate redirected stderr.
        if last.elapsed().as_millis() >= 100 || done == size {
            job.progress(
                done as f32 / size.max(1) as f32,
                "Installing verified files",
            );
            last = std::time::Instant::now();
        }
    }
    ensure!(done == size, "Incomplete file in the runtime archive");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn all_downloads_are_pinned_and_use_https() {
        let mut packages = vec![Package::Whisper, Package::Ffmpeg];
        packages.extend(Compute::ALL.iter().copied().map(Package::Runtime));
        packages.extend(Vision::ALL.iter().copied().map(Package::Model));
        packages.extend(Speech::ALL.iter().copied().map(Package::Speech));
        for p in packages {
            for f in p.files() {
                assert!(f.url.starts_with("https://") && !f.url.contains("/main/") && f.size > 0);
                assert_eq!(f.sha.len(), 64);
                assert!(f.sha.bytes().all(|b| b.is_ascii_hexdigit()));
            }
        }
    }
    #[test]
    fn registry_model_metadata_links_to_the_matching_license() {
        let gemma = Package::Model(Vision::Gemma);
        assert_eq!(
            gemma.terms(),
            (
                "Apache-2.0",
                "https://ai.google.dev/gemma/docs/gemma_4_license"
            )
        );
        let (name, link) = Package::Model(Vision::Lite).terms();
        assert_eq!(name, "LFM Open License v1.0");
        assert!(link.ends_with("/LICENSE"));
    }
    #[test]
    fn each_runtime_verifies_its_own_executable_and_libraries() {
        let ffmpeg = runtime_files(Package::Ffmpeg);
        assert_eq!(ffmpeg.len(), 2);
        assert_eq!(ffmpeg[0].0, "ffmpeg.exe");
        assert_eq!(ffmpeg[1].0, "ffprobe.exe");
        assert!(
            ffmpeg
                .iter()
                .all(|(_, hash)| hash.len() == 64 && hash.bytes().all(|c| c.is_ascii_hexdigit()))
        );
        for (pkg, expected, backend) in [
            (Package::Runtime(Compute::Vulkan), 31, "ggml-vulkan.dll"),
            (Package::Runtime(Compute::Cpu), 30, "ggml-cpu-x64.dll"),
            (Package::Runtime(Compute::Cuda), 34, "cublasLt64_12.dll"),
            (Package::Whisper, 16, "whisper.dll"),
        ] {
            let entries = runtime_files(pkg);
            let names: HashSet<_> = entries.iter().map(|(name, _)| *name).collect();
            assert_eq!(names.len(), expected);
            assert_eq!(entries.len(), expected);
            assert!(names.contains(backend) && names.contains(pkg.executable().unwrap()));
            assert!(names.contains("ggml.dll") && names.contains("ggml-base.dll"));
            assert!(entries.iter().all(|(name, hash)| hash.len() == 64
                && hash.bytes().all(|c| c.is_ascii_hexdigit())
                && !name.contains(['/', '\\', ':'])));
        }
        let root = tempfile::tempdir().unwrap();
        fs::write(root.path().join("ggml-other.dll"), b"unexpected").unwrap();
        assert!(
            verify_runtime(Package::Whisper, root.path(), &Job::default())
                .unwrap_err()
                .to_string()
                .contains("Unexpected backend")
        );
    }
    #[test]
    fn archive_entries_are_flattened_filtered_and_bounded() {
        for name in ["bin/ffplay.exe", "bin/extra.dll", "doc/index.html"] {
            assert!(archive_filename(name, "ffmpeg.exe").unwrap().is_none());
        }
        assert_eq!(
            archive_filename("bin/ffprobe.exe", "ffmpeg.exe")
                .unwrap()
                .as_deref(),
            Some("ffprobe.exe")
        );
        for path in [
            "../../llama.dll",
            "C:/path/secret.dll",
            "bad\\path.dll",
            "/file.exe",
            "name.dll:stream",
        ] {
            assert!(archive_filename(path, "whisper-cli.exe").is_err());
        }
        assert_eq!(
            archive_filename("Release/whisper-cli.exe", "whisper-cli.exe")
                .unwrap()
                .unwrap(),
            "whisper-cli.exe"
        );
        assert!(
            archive_filename("Release/command.exe", "whisper-cli.exe")
                .unwrap()
                .is_none()
        );
        assert!(
            copy_checked(
                &mut "too many".as_bytes(),
                &mut Vec::new(),
                1,
                &Job::default()
            )
            .is_err()
        );
    }
    #[test]
    fn short_reads_do_not_generate_a_progress_event_per_byte() {
        struct Tiny(usize);
        impl Read for Tiny {
            fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
                if self.0 == 0 {
                    return Ok(0);
                }
                self.0 -= 1;
                buf[0] = b'.';
                Ok(1)
            }
        }
        let count = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let sink = count.clone();
        let job = Job::new(Default::default(), move |_, _| {
            sink.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        });
        copy_checked(&mut Tiny(10_000), &mut Vec::new(), 10_000, &job).unwrap();
        assert!((1..10).contains(&count.load(std::sync::atomic::Ordering::Relaxed)));
    }
    #[test]
    fn new_profiles_use_vulkan_and_never_double_count_ears() {
        let tmp = tempfile::tempdir().unwrap();
        let profile = Profile::isolated(tmp.path().to_owned());
        let mut config = Detection {
            mode: Mode::Director,
            model: Vision::Lite,
            ears: true,
            ..Default::default()
        };
        assert_eq!(
            required(&profile, &config),
            [
                Package::Runtime(Compute::Vulkan),
                Package::Model(Vision::Lite)
            ]
        );
        config.mode = Mode::Signals;
        config.ears = false;
        assert!(required(&profile, &config).is_empty());
    }
    #[test]
    fn rejects_a_corrupt_model_and_premature_cancellation() {
        let tmp = tempfile::tempdir().unwrap();
        let path = tmp.path().join("bad.gguf");
        fs::write(&path, "not the model").unwrap();
        let job = Job::default();
        assert!(
            verify(&path, QWEN[0].sha, &job)
                .unwrap_err()
                .to_string()
                .contains("SHA-256")
        );
        job.stop.cancel();
        assert!(verify(&path, QWEN[0].sha, &job).is_err());
    }
}
