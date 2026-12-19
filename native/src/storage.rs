//! The portable and installed editions never share writable state. Each scan
//! has its own atomic JSON record, so one bad file cannot hide the library.
use crate::{
    job::{self, Job},
    model::{Clip, Detection, Export, Line, Media, Scan, now},
};
use anyhow::{Context, Result, bail, ensure};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    env,
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
};

const RECORD_LIMIT: u64 = 128 * 1024 * 1024;

#[derive(Clone, Debug)]
pub struct Profile {
    pub root: PathBuf,
    /// Optional location of the previous edition. Always read-only here.
    pub shared: Option<PathBuf>,
}

fn absolute_env(name: &str) -> Option<PathBuf> {
    env::var_os(name)
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
}

impl Profile {
    pub fn discover() -> Result<Self> {
        if let Some(dir) = env::var_os("CLIPPER_NATIVE_HOME") {
            let root = PathBuf::from(dir);
            ensure!(
                root.is_absolute(),
                "CLIPPER_NATIVE_HOME must be an absolute folder"
            );
            return Ok(Self {
                root,
                shared: absolute_env("CLIPPER_SHARED_HOME"),
            });
        }
        #[cfg(windows)]
        let path = absolute_env("LOCALAPPDATA")
            .context("Missing LOCALAPPDATA")?
            .join("Clipper");
        #[cfg(not(windows))]
        let path = absolute_env("XDG_DATA_HOME")
            .or_else(|| absolute_env("HOME").map(|p| p.join(".local/share")))
            .context("Set HOME or XDG_DATA_HOME")?
            .join("clipper");
        Ok(Self {
            root: path.join("Native"),
            shared: Some(path),
        })
    }

    pub fn isolated(root: PathBuf) -> Self {
        Self { root, shared: None }
    }

    pub fn legacy_library(&self) -> Option<PathBuf> {
        self.shared.as_ref().map(|p| p.join("library/library.json"))
    }

    pub fn preferences(&self) -> Result<Preferences> {
        let file = self.root.join("preferences.json");
        if !file.try_exists()? {
            return Ok(Preferences::default());
        }
        let mut prefs: Preferences = read_json(&file, 2 << 20)?;
        ensure!(prefs.schema == 1, "These settings require a newer Clipper");
        prefs.detection.validate()?;
        prefs.volume = prefs.volume.clamp(0., 1.);
        prefs.inspector_width = prefs.inspector_width.clamp(276., 500.);
        prefs.viewer_fraction = prefs.viewer_fraction.clamp(0.32, 0.80);
        Ok(prefs)
    }

    pub fn save_preferences(&self, settings: &Preferences) -> Result<()> {
        ensure!(
            settings.schema == 1,
            "Cannot write this preferences version"
        );
        settings.detection.validate()?;
        job::store(&self.root.join("preferences.json"), settings)
    }

    fn scan_path(&self, id: &str) -> Result<PathBuf> {
        ensure!(
            id.len() == 24 && id.bytes().all(|b| b.is_ascii_hexdigit()),
            "Invalid library ID"
        );
        Ok(self.root.join("scans").join(format!("{id}.json")))
    }

    fn lock(&self) -> Result<File> {
        fs::create_dir_all(&self.root)?;
        let file = File::options()
            .create(true)
            .truncate(false)
            .write(true)
            .read(true)
            .open(self.root.join("library.lock"))?;
        file.try_lock()
            .context("Another window is updating the library. Try again.")?;
        Ok(file)
    }

    pub fn load(&self, id: &str) -> Result<Scan> {
        let path = self.scan_path(id)?;
        let record: Record = read_json(&path, RECORD_LIMIT)?;
        ensure!(
            record.schema == 1 && record.scan.id == id && record.scan.revision > 0,
            "Unsupported or damaged scan record"
        );
        for clip in &record.scan.clips {
            clip.validate()?;
        }
        Ok(record.scan)
    }

    /// A stale writer must never silently discard another window's changes.
    pub fn save(&self, scan: &mut Scan) -> Result<()> {
        scan.settings.validate()?;
        let _lock = self.lock()?;
        if scan.id.is_empty() {
            let mut bytes = [0; 12];
            getrandom::fill(&mut bytes)?;
            scan.id = bytes.iter().map(|n| format!("{n:02x}")).collect();
        }
        let path = self.scan_path(&scan.id)?;
        if path.try_exists()? {
            let old = self.load(&scan.id)?;
            ensure!(
                old.revision == scan.revision,
                "This scan changed in another window. Reopen it or save a copy."
            );
        } else {
            ensure!(
                scan.revision == 0,
                "This scan was removed in another window. Save a copy to keep your edits."
            );
        }
        for clip in &scan.clips {
            clip.validate()?;
        }
        if scan.created.is_empty() {
            scan.created = now();
        }
        let revision = scan
            .revision
            .checked_add(1)
            .context("Revision limit reached")?;
        let mut summary = Summary::from(&*scan);
        let updated = now();
        summary.updated.clone_from(&updated);
        let previous = std::mem::replace(&mut scan.updated, updated);
        scan.revision = revision;
        let result = write_record(&path, &summary, scan);
        if result.is_err() {
            scan.revision -= 1;
            scan.updated = previous;
        }
        result
    }

    pub fn list(&self) -> Result<Catalog> {
        let dir = self.root.join("scans");
        let mut catalog = Catalog::default();
        if !dir.try_exists()? {
            return Ok(catalog);
        }
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let path = entry.path();
            if path.extension().is_none_or(|s| s != "json") || !entry.file_type()?.is_file() {
                continue;
            }
            let result = (|| -> Result<Summary> {
                let header: Header = read_json(&path, RECORD_LIMIT)?;
                ensure!(
                    header.schema == 1 && self.scan_path(&header.summary.id)? == path,
                    "Invalid scan header"
                );
                Ok(header.summary)
            })();
            match result {
                Ok(summary) => catalog.scans.push(summary),
                Err(e) => catalog
                    .errors
                    .push(format!("{}: {e}", entry.file_name().to_string_lossy())),
            }
        }
        catalog.scans.sort_by(|a, b| {
            b.created
                .cmp(&a.created)
                .then_with(|| b.updated.cmp(&a.updated))
        });
        Ok(catalog)
    }

    pub fn archive(&self, id: &str, revision: u64) -> Result<()> {
        let _lock = self.lock()?;
        let record = self.load(id)?;
        ensure!(
            record.revision == revision,
            "This scan changed in another window. Reopen it first."
        );
        let dir = self.root.join("archived");
        fs::create_dir_all(&dir)?;
        let dest = dir.join(format!("{id}-{revision}.json"));
        ensure!(!dest.try_exists()?, "A copy already exists in the archive");
        fs::rename(self.scan_path(id)?, dest)?;
        Ok(())
    }

    /// Preserve decisions for matching cuts of the same source on rescans.
    /// File identity is checked again when the user previews or exports.
    pub fn inherit(&self, scan: &mut Scan, job: &Job) -> Result<()> {
        if scan.clips.is_empty() || scan.revision > 0 {
            return Ok(());
        }
        let mut wanted = HashMap::new();
        for (i, clip) in scan.clips.iter().enumerate() {
            wanted.insert(clip_key(clip), i);
        }
        for summary in self.list()?.scans {
            job.check()?;
            if wanted.is_empty() {
                break;
            }
            if summary.id == scan.id {
                continue;
            }
            let Ok(other) = self.load(&summary.id) else {
                continue;
            };
            for previous in other.clips {
                let key = clip_key(&previous);
                if let Some(&index) = wanted.get(&key) {
                    let current = &mut scan.clips[index];
                    if previous.media.size_bytes != 0
                        && previous.media.size_bytes != current.media.size_bytes
                    {
                        continue;
                    }
                    if previous.media.modified_ms != 0
                        && previous.media.modified_ms != current.media.modified_ms
                    {
                        continue;
                    }
                    current.keep = previous.keep;
                    current.tags = previous.tags;
                    current.note = previous.note;
                    current.exports = previous.exports;
                    wanted.remove(&key);
                }
            }
        }
        Ok(())
    }

    /// The source file is opened for reading only. IDs are derived from the
    /// previous scan identity and re-import never overwrites subsequent edits.
    pub fn import(&self, path: &Path, job: &Job) -> Result<ImportReport> {
        job.check()?;
        let data: Value = read_json(path, RECORD_LIMIT)?;
        ensure!(
            data["schema"].as_u64().unwrap_or(1) == 1,
            "Unsupported library version"
        );
        let scans = data["scans"]
            .as_array()
            .context("Choose a Clipper 0.9 library.json")?;
        let mut report = ImportReport::default();
        let mut known: HashSet<_> = self.list()?.scans.into_iter().map(|s| s.id).collect();
        for (i, raw) in scans.iter().enumerate() {
            job.check()?;
            job.item(i, scans.len())
                .progress(0., "Importing review history");
            let mut scan = match legacy_scan(raw) {
                Ok(scan) => scan,
                Err(e) => {
                    report.errors.push(format!("Scan {}: {e}", i + 1));
                    continue;
                }
            };
            if known.contains(&scan.id) {
                report.skipped += 1;
                continue;
            }
            self.save(&mut scan)?;
            known.insert(scan.id);
            report.imported += 1;
        }
        job.progress(1., "Library import complete");
        Ok(report)
    }
}

fn clip_key(clip: &Clip) -> (String, i64, i64) {
    let path = clip.source.to_string_lossy();
    #[cfg(windows)]
    let path = path
        .trim_start_matches(r"\\?\")
        .replace('/', "\\")
        .to_lowercase();
    (
        path.to_string(),
        (clip.start * 100.).round() as i64,
        (clip.end * 100.).round() as i64,
    )
}

pub(crate) fn read_json<T: DeserializeOwned>(path: &Path, limit: u64) -> Result<T> {
    let file = File::open(path).with_context(|| format!("Opening {}", path.display()))?;
    ensure!(
        file.metadata()?.len() <= limit,
        "File too large: {}",
        path.display()
    );
    let mut data = Vec::new();
    file.take(limit + 1).read_to_end(&mut data)?;
    ensure!(data.len() as u64 <= limit, "File exceeds the size limit");
    serde_json::from_slice(&data).with_context(|| format!("Reading {}", path.display()))
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct Preferences {
    pub schema: u32,
    pub detection: Detection,
    pub export: Export,
    pub last_scan: String,
    pub volume: f32,
    pub inspector_width: f32,
    pub viewer_fraction: f32,
    pub loop_playback: bool,
}

impl Default for Preferences {
    fn default() -> Self {
        Self {
            schema: 1,
            detection: Detection::default(),
            export: Export::default(),
            last_scan: String::new(),
            volume: 0.75,
            inspector_width: 318.,
            viewer_fraction: 0.59,
            loop_playback: false,
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct Summary {
    pub id: String,
    pub title: String,
    pub created: String,
    pub updated: String,
    pub imported: bool,
    pub files: usize,
    pub count: usize,
    pub kept: usize,
    pub exported: usize,
}

impl From<&Scan> for Summary {
    fn from(s: &Scan) -> Self {
        Self {
            id: s.id.clone(),
            title: s.title(),
            created: s.created.clone(),
            updated: s.updated.clone(),
            imported: s.imported,
            files: s.files,
            count: s.clips.len(),
            kept: s.kept(),
            exported: s.clips.iter().map(|clip| clip.exports.len()).sum(),
        }
    }
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct Catalog {
    pub scans: Vec<Summary>,
    pub errors: Vec<String>,
}

#[derive(Deserialize)]
struct Record {
    schema: u32,
    scan: Scan,
}
#[derive(Deserialize)]
struct Header {
    schema: u32,
    summary: Summary,
}

fn write_record(path: &Path, summary: &Summary, scan: &Scan) -> Result<()> {
    #[derive(Serialize)]
    struct WriteRecord<'a> {
        schema: u32,
        summary: &'a Summary,
        scan: &'a Scan,
    }
    job::store_limited(
        path,
        &WriteRecord {
            schema: 1,
            summary,
            scan,
        },
        RECORD_LIMIT,
    )
}

#[derive(Default, Debug, Serialize)]
pub struct ImportReport {
    pub imported: usize,
    pub skipped: usize,
    pub errors: Vec<String>,
}

fn text(v: &Value) -> String {
    v.as_str().unwrap_or_default().trim().to_owned()
}
fn number(v: &Value) -> f64 {
    v.as_f64().unwrap_or_default()
}

fn legacy_scan(raw: &Value) -> Result<Scan> {
    let files = raw["files"].as_array().context("Missing file list")?;
    let mut hasher = Sha256::new();
    hasher.update(b"clipper-legacy-scan:");
    let id = text(&raw["scan_id"]);
    if id.is_empty() {
        hasher.update(serde_json::to_vec(raw)?);
    } else {
        hasher.update(id.as_bytes());
    }
    let mut scan = Scan {
        id: format!("{:x}", hasher.finalize())[..24].to_owned(),
        created: text(&raw["created_at"]),
        imported: true,
        backend: "Clipper 0.9".to_owned(),
        files: files.len(),
        ..Default::default()
    };
    let input = text(&raw["input"]);
    if !input.is_empty() {
        scan.inputs.push(input.into());
    }
    for file in files {
        let source = PathBuf::from(text(&file["path"]));
        if source.as_os_str().is_empty() {
            scan.errors.push("A record had no source path".into());
            continue;
        }
        if scan.inputs.is_empty() {
            scan.inputs.push(source.clone());
        }
        if let Some(error) = file["error"].as_str() {
            scan.errors.push(error.to_owned());
        }
        let info = &file["info"];
        let media = Media {
            duration: number(&info["duration"]),
            width: info["width"].as_u64().unwrap_or(0) as u32,
            height: info["height"].as_u64().unwrap_or(0) as u32,
            size_bytes: info["size_bytes"].as_u64().unwrap_or(0),
            audio_tracks: usize::from(info["has_audio"].as_bool().unwrap_or(false)),
            video_codec: text(&info["video_codec"]),
            ..Default::default()
        };
        for item in file["clips"].as_array().into_iter().flatten() {
            let start = number(&item["start"]);
            let end = number(&item["end"]);
            let evidence = &item["evidence"];
            let mut reason = text(&item["reason"]);
            if reason.is_empty() {
                reason = text(&evidence["summary"]);
            }
            if reason.is_empty() {
                reason = "Imported highlight".into();
            }
            let transcript = evidence["transcript"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|line| {
                    let parsed: Line = serde_json::from_value(line.clone()).ok()?;
                    (parsed.end > parsed.start && !parsed.text.is_empty()).then_some(parsed)
                })
                .collect();
            let mut clip = Clip {
                source: source.clone(),
                media: media.clone(),
                start,
                end,
                peak: item["peak"]
                    .as_f64()
                    .unwrap_or(start.midpoint(end))
                    .max(start)
                    .min(end),
                score: (number(&item["score"]).clamp(0., 1.) * 100.).round() as u8,
                audio: number(&item["audio_score"]) as f32,
                motion: number(&item["visual_score"]) as f32,
                reason,
                evidence: text(&evidence["director"]),
                engine: "Clipper 0.9".into(),
                focus_x: 0.5,
                transcript,
                keep: item["keep"].as_bool().unwrap_or(true),
                note: item["note"].as_str().unwrap_or_default().to_owned(),
                tags: item["tags"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join(", "),
                exports: item["exports"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(|v| v["path"].as_str())
                    .filter(|s| !s.is_empty())
                    .map(PathBuf::from)
                    .collect(),
                ..Default::default()
            };
            if clip.media.duration <= 0. {
                clip.media.duration = end;
            }
            if let Err(e) = clip.validate() {
                scan.warnings.push(e.to_string());
                continue;
            }
            scan.clips.push(clip);
        }
    }
    if scan.inputs.is_empty() {
        bail!("Scan has no input")
    }
    Ok(scan)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn import_is_idempotent_and_never_mutates_original() {
        let temp = tempfile::tempdir().unwrap();
        let profile = Profile::isolated(temp.path().join("Native"));
        let source = temp.path().join("old.json");
        let old = json!({"schema":1, "scans":[{"scan_id":"../../bad",
            "input":"old.mp4","created_at":"2024-04-05T12:00:00Z","files":[{"path":"old.mp4",
            "info":{"duration":180.0,"width":640,"height":480,"has_audio":true},"clips":[
            {"start":2,"end":10,"score":0.9,"keep":false,"note":"check","tags":["ranked","solo"],
             "evidence":{"director":"WON","transcript":[{"start":3,"end":4,"text":"Nice"}]},
             "exports":[{"path":"a.mp4"}]}]}]}]});
        fs::write(&source, old.to_string()).unwrap();
        let job = Job::default();
        assert_eq!(profile.import(&source, &job).unwrap().imported, 1);
        let summary = profile.list().unwrap().scans.remove(0);
        let mut scan = profile.load(&summary.id).unwrap();
        assert!(scan.imported && !scan.clips[0].keep);
        assert_eq!(scan.clips[0].tags, "ranked, solo");
        assert_eq!(scan.clips[0].exports[0], Path::new("a.mp4"));
        assert_eq!(scan.clips[0].transcript[0].text, "Nice");
        scan.clips[0].note = "revised".into();
        profile.save(&mut scan).unwrap();
        assert_eq!(profile.import(&source, &job).unwrap().skipped, 1);
        assert_eq!(profile.load(&summary.id).unwrap().clips[0].note, "revised");
        assert_eq!(fs::read_to_string(&source).unwrap(), old.to_string());
        assert!(profile.load("../../bad").is_err());
    }

    #[test]
    fn conflicting_edits_are_rejected_and_archiving_keeps_a_copy() {
        let temp = tempfile::tempdir().unwrap();
        let profile = Profile::isolated(temp.path().to_owned());
        let mut first = Scan::default();
        profile.save(&mut first).unwrap();
        let mut stale = first.clone();
        first.backend = "Vulkan".into();
        profile.save(&mut first).unwrap();
        assert!(profile.save(&mut stale).is_err());
        assert_eq!(profile.load(&first.id).unwrap().backend, "Vulkan");
        assert!(profile.archive(&stale.id, stale.revision).is_err());
        profile.archive(&first.id, first.revision).unwrap();
        assert!(profile.save(&mut first).is_err());
        assert!(profile.list().unwrap().scans.is_empty());
        assert_eq!(
            fs::read_dir(profile.root.join("archived")).unwrap().count(),
            1
        );
    }

    #[test]
    fn preferences_roundtrip_and_invalid_schema_is_rejected() {
        let temp = tempfile::tempdir().unwrap();
        let profile = Profile::isolated(temp.path().to_owned());
        let mut prefs = profile.preferences().unwrap();
        prefs.detection.sensitivity = 79;
        profile.save_preferences(&prefs).unwrap();
        assert_eq!(profile.preferences().unwrap().detection.sensitivity, 79);
        fs::write(profile.root.join("preferences.json"), r#"{"schema":9}"#).unwrap();
        assert!(profile.preferences().is_err());
    }
}
