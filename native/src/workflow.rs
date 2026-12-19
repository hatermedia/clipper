//! Durable scan requests. Only one desktop instance owns the background queue.
//! Jobs carry the options that were shown when they were added, including the
//! output directory to exclude. Downloads are never started here.
use crate::{
    job::{self, Job, Stop},
    media::{self, Tools},
    model::{Detection, Mode, Scan, label, now},
    scan,
    storage::Profile,
};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, HashSet},
    fs::{self, File},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const MAX_JOBS: usize = 5000;
const MAX_BYTES: u64 = 64 << 20;
const SETTLE_SECONDS: u64 = 15;

pub fn active_game() -> Option<String> {
    crate::game_guard::game_running()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Request {
    pub inputs: Vec<PathBuf>,
    pub exclude: PathBuf,
    pub settings: Detection,
}

impl Request {
    pub fn name(&self) -> String {
        match self.inputs.as_slice() {
            [] => "No footage".into(),
            [one] => label(one),
            [first, rest @ ..] => format!("{} + {}", label(first), rest.len()),
        }
    }

    pub fn run(&self, profile: &Profile, tools: &Tools, job: &Job) -> Result<Scan> {
        let mut result = scan::scan(
            tools,
            profile,
            &self.inputs,
            &self.exclude,
            &self.settings,
            &job.part(0., 0.97),
        )?;
        job.progress(0.97, "Saving to the library");
        profile.inherit(&mut result, job)?;
        job.check()?;
        profile.save(&mut result)?;
        job.progress(1., "Scan saved");
        Ok(result)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum State {
    Waiting,
    Running,
    Finished,
    Failed,
    Stopped,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Entry {
    pub id: u64,
    pub request: Request,
    pub added: String,
    pub state: State,
    pub attempts: u8,
    pub detail: String,
    pub scan_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct Seen {
    bytes: u64,
    modified: u64,
    stable_since: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Watch {
    pub folder: PathBuf,
    pub settings: Detection,
    pub exclude: PathBuf,
    pub issue: String,
    known: BTreeMap<PathBuf, Seen>,
    baseline: bool,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct List {
    pub paused: bool,
    pub entries: Vec<Entry>,
    pub watches: Vec<Watch>,
    next_id: u64,
}

#[derive(Serialize, Deserialize)]
struct Record {
    schema: u32,
    list: List,
}

pub struct Queue {
    file: PathBuf,
    _ownership: File,
    pub list: List,
}

impl Queue {
    pub fn open(profile: &Profile) -> Result<Self> {
        fs::create_dir_all(&profile.root)?;
        let ownership = File::options()
            .create(true)
            .truncate(false)
            .write(true)
            .open(profile.root.join("queue.lock"))?;
        ownership
            .try_lock()
            .context("The scan queue is open in another window")?;
        let file = profile.root.join("queue.json");
        let mut list = if file.try_exists()? {
            let record: Record = crate::storage::read_json(&file, MAX_BYTES)?;
            ensure!(
                record.schema == 1,
                "A newer Clipper is required for this queue"
            );
            record.list
        } else {
            List::default()
        };
        let mut changed = false;
        let mut ids = HashSet::new();
        for entry in &mut list.entries {
            ensure!(
                ids.insert(entry.id) && entry.id <= list.next_id,
                "Invalid queue record"
            );
            if entry.state == State::Running {
                changed = true;
                if entry.attempts >= 3 {
                    entry.state = State::Failed;
                    entry.detail =
                        "Interrupted three times. Check the recording before retrying.".into();
                } else {
                    entry.state = State::Waiting;
                    entry.detail = "Interrupted on exit. Waiting to resume.".into();
                }
            }
        }
        let queue = Self {
            file,
            _ownership: ownership,
            list,
        };
        if changed {
            queue.save()?;
        }
        Ok(queue)
    }

    pub fn save(&self) -> Result<()> {
        #[derive(Serialize)]
        struct Borrowed<'a> {
            schema: u32,
            list: &'a List,
        }
        job::store_limited(
            &self.file,
            &Borrowed {
                schema: 1,
                list: &self.list,
            },
            MAX_BYTES,
        )
        .context("Could not save the scan queue")
    }

    pub fn update<T>(&mut self, edit: impl FnOnce(&mut List) -> Result<T>) -> Result<T> {
        let backup = self.list.clone();
        match edit(&mut self.list).and_then(|r| self.save().map(|()| r)) {
            Ok(value) => Ok(value),
            Err(error) => {
                self.list = backup;
                Err(error)
            }
        }
    }

    pub fn take_next(&mut self) -> Result<Option<(u64, Request)>> {
        if self.list.paused || self.list.entries.iter().any(|e| e.state == State::Running) {
            return Ok(None);
        }
        let Some(index) = self
            .list
            .entries
            .iter()
            .position(|e| e.state == State::Waiting)
        else {
            return Ok(None);
        };
        self.update(|list| {
            let entry = &mut list.entries[index];
            entry.state = State::Running;
            entry.attempts = entry.attempts.saturating_add(1);
            entry.detail.clear();
            Ok(Some((entry.id, entry.request.clone())))
        })
    }
}

impl List {
    pub fn add(&mut self, request: Request) -> Result<u64> {
        ensure!(
            !request.inputs.is_empty(),
            "Choose footage before adding a scan"
        );
        ensure!(
            self.entries.len() < MAX_JOBS,
            "Queue full. Clear finished scans first."
        );
        request.settings.validate()?;
        self.next_id = self.next_id.checked_add(1).context("Queue ID exhausted")?;
        self.entries.push(Entry {
            id: self.next_id,
            request,
            added: now(),
            state: State::Waiting,
            attempts: 0,
            detail: String::new(),
            scan_id: String::new(),
        });
        Ok(self.next_id)
    }

    pub fn entry(&mut self, id: u64) -> Result<&mut Entry> {
        self.entries
            .iter_mut()
            .find(|e| e.id == id)
            .context("Queue entry no longer exists")
    }

    pub fn watch(&mut self, folder: PathBuf, settings: Detection, exclude: PathBuf) -> Result<()> {
        settings.validate()?;
        ensure!(
            settings.mode != Mode::Server,
            "Choose Quick scan or AI director for watched folders"
        );
        let folder = folder.canonicalize()?;
        ensure!(folder.is_dir(), "Choose a folder of recordings");
        ensure!(
            self.watches.iter().all(|w| w.folder != folder),
            "This folder is already watched"
        );
        ensure!(self.watches.len() < 32, "Choose up to 32 watch folders");
        ensure!(
            exclude.canonicalize().ok().as_ref() != Some(&folder),
            "Choose a separate export folder before watching this one"
        );
        self.watches.push(Watch {
            folder,
            settings,
            exclude,
            issue: String::new(),
            known: BTreeMap::new(),
            baseline: false,
        });
        Ok(())
    }
}

pub type Snapshot = BTreeMap<PathBuf, (u64, u64)>;

impl Watch {
    pub fn initializing(&self) -> bool {
        !self.baseline
    }

    pub fn snapshot(&self, stop: &Stop) -> Result<Snapshot> {
        let inputs = media::discover(
            std::slice::from_ref(&self.folder),
            self.settings.recursive,
            &self.exclude,
            stop,
        )?;
        ensure!(
            inputs.errors.is_empty(),
            "{}",
            inputs.errors.first().map_or("", String::as_str)
        );
        let mut files = BTreeMap::new();
        for file in inputs.files {
            stop.check()?;
            let stamp = media::stamp(&file)?;
            files.insert(file, stamp);
        }
        Ok(files)
    }

    /// Only commit a complete snapshot. A transient missing folder must not turn
    /// every existing video into a new recording when the disk comes back.
    pub fn observe(
        &mut self,
        snapshot: Snapshot,
        ignored: &HashSet<PathBuf>,
    ) -> (bool, Vec<Request>) {
        let time = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        self.observe_at(snapshot, ignored, time)
    }

    fn observe_at(
        &mut self,
        snapshot: Snapshot,
        ignored: &HashSet<PathBuf>,
        time: u64,
    ) -> (bool, Vec<Request>) {
        let mut ready = Vec::new();
        let mut changed =
            !self.baseline || !self.issue.is_empty() || self.known.len() != snapshot.len();
        self.issue.clear();
        self.known.retain(|path, _| snapshot.contains_key(path));
        for (path, (bytes, modified)) in snapshot {
            if self
                .known
                .get(&path)
                .is_none_or(|s| s.bytes != bytes || s.modified != modified)
            {
                changed = true;
                let stable_since = (self.baseline && !ignored.contains(&path)).then_some(time);
                self.known.insert(
                    path,
                    Seen {
                        bytes,
                        modified,
                        stable_since,
                    },
                );
                continue;
            }
            let Some(seen) = self.known.get_mut(&path) else {
                continue;
            };
            if ignored.contains(&path) && seen.stable_since.take().is_some() {
                changed = true;
            }
            if bytes > 0
                && seen
                    .stable_since
                    .is_some_and(|t| time.saturating_sub(t) >= SETTLE_SECONDS)
            {
                changed = true;
                seen.stable_since = None;
                ready.push(Request {
                    inputs: vec![path],
                    exclude: self.exclude.clone(),
                    settings: self.settings.clone(),
                });
            }
        }
        self.baseline = true;
        (changed, ready)
    }

    pub fn same_folder(&self, path: &Path) -> bool {
        self.folder == path
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn request() -> Request {
        Request {
            inputs: vec!["game.mp4".into()],
            exclude: PathBuf::new(),
            settings: Detection::default(),
        }
    }

    #[test]
    fn queue_is_owned_persistent_and_does_not_retry_forever() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let profile = Profile::isolated(temp.path().to_owned());
        {
            let mut queue = Queue::open(&profile)?;
            assert!(Queue::open(&profile).is_err());
            queue.update(|list| {
                list.paused = true;
                list.add(request())
            })?;
            assert!(queue.take_next()?.is_none());
        }
        for _ in 0..3 {
            let mut queue = Queue::open(&profile)?;
            queue.update(|list| {
                list.paused = false;
                Ok(())
            })?;
            assert_eq!(queue.take_next()?.unwrap().0, 1);
            assert!(queue.take_next()?.is_none());
        }
        let mut queue = Queue::open(&profile)?;
        assert!(queue.take_next()?.is_none());
        assert_eq!(queue.list.entries[0].state, State::Failed);
        Ok(())
    }

    #[test]
    fn watcher_baselines_waits_for_stable_media_and_ignores_own_outputs() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let mut list = List::default();
        list.watch(temp.path().to_owned(), Detection::default(), PathBuf::new())?;
        let watch = &mut list.watches[0];
        let ignored = HashSet::from([PathBuf::from("mine.mp4")]);
        let mut snapshot = Snapshot::from([("old.mp4".into(), (10, 1))]);
        assert!(
            watch
                .observe_at(snapshot.clone(), &ignored, 10)
                .1
                .is_empty()
        );
        snapshot.insert("new.mp4".into(), (100, 2));
        snapshot.insert("mine.mp4".into(), (100, 2));
        assert!(
            watch
                .observe_at(snapshot.clone(), &ignored, 20)
                .1
                .is_empty()
        );
        snapshot.insert("new.mp4".into(), (200, 3));
        assert!(
            watch
                .observe_at(snapshot.clone(), &ignored, 35)
                .1
                .is_empty()
        );
        assert!(
            watch
                .observe_at(snapshot.clone(), &ignored, 49)
                .1
                .is_empty()
        );
        let ready = watch.observe_at(snapshot.clone(), &ignored, 50).1;
        assert_eq!(ready.len(), 1);
        assert_eq!(ready[0].name(), "new.mp4");
        assert!(!watch.observe_at(snapshot, &ignored, 90).0);
        Ok(())
    }
}
