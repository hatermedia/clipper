use super::{
    Dialog, Draft, Inspector, Notice, Outcome, Page, Workbench, count, human_path, theme, work,
};
use anyhow::{Context as _, Result, ensure};
use clipper_core::{
    assets::Package,
    export, job, media,
    model::{MANUAL_ENGINE, Scan, label},
    scan,
    storage::Summary,
    workflow::List,
};
use std::{
    collections::HashSet,
    path::PathBuf,
    time::{Duration, Instant},
};

impl Workbench {
    pub(super) fn navigate(&mut self, page: Page) {
        if self.page == page {
            return;
        }
        if !self.flush() {
            return;
        }
        self.page = page;
        self.expanded = false;
        self.player.pause();
        if page == Page::Library && !self.busy() {
            self.refresh_catalog();
        } else if page == Page::Review && self.player.texture.is_none() {
            self.show_poster();
        }
    }

    pub(super) fn pick(&mut self, folder: bool, append: bool) {
        if self.busy() || !self.flush() {
            return;
        }
        self.player.pause();
        let dialog = rfd::FileDialog::new();
        let chosen = if folder {
            dialog
                .set_title("Open a folder of recordings")
                .pick_folder()
                .map(|p| vec![p])
        } else {
            dialog
                .set_title("Open recordings")
                .add_filter("Video", media::EXTENSIONS)
                .pick_files()
        };
        if let Some(mut files) = chosen {
            if append {
                let mut combined = self.paths.clone();
                combined.append(&mut files);
                files = combined;
            }
            self.choose_inputs(files);
        }
    }

    pub(super) fn choose_inputs(&mut self, paths: Vec<PathBuf>) {
        if paths.is_empty() || self.busy() || !self.flush() {
            return;
        }
        let mut seen = HashSet::new();
        let roots = paths
            .into_iter()
            .filter(|path| seen.insert(path.clone()))
            .collect::<Vec<_>>();
        self.page = Page::Review;
        self.inspector = Inspector::Scan;
        self.player.pause();
        let Some(tools) = self.tools.clone() else {
            self.clear_review();
            self.paths = roots;
            self.dialog = Some(Dialog::Setup(vec![Package::Ffmpeg]));
            return;
        };
        let detection = self.prefs.detection.clone();
        let exclude = self.prefs.export.folder.clone();
        self.start("Opening footage", move |job| {
            work::Inputs::inspect(&tools, roots, &detection, exclude, job)
                .map(Box::new)
                .map(Outcome::Inputs)
        });
    }

    pub(super) fn clear_review(&mut self) {
        self.player.clear();
        self.draft = None;
        self.search.clear();
        self.kept_only = false;
        self.visible.clear();
        self.selected = None;
        self.expanded = false;
        self.scrubbing = None;
        self.scan = None;
        self.paths.clear();
        self.files.clear();
        self.source = None;
        self.inspector = Inspector::Scan;
        self.prefs.last_scan.clear();
    }

    pub(super) fn mark_dirty(&mut self) {
        self.dirty_since = Some(Instant::now());
        self.ctx.request_repaint_after(Duration::from_millis(600));
    }

    pub(super) fn remember(&mut self, scan: &Scan) {
        self.catalog.scans.retain(|s| s.id != scan.id);
        self.catalog.scans.insert(0, Summary::from(scan));
    }

    pub(super) fn flush(&mut self) -> bool {
        if self.dirty_since.is_none() {
            return true;
        }
        let Some(scan) = &mut self.scan else {
            return false;
        };
        if let Err(e) = self.profile.save(scan) {
            self.save_error = format!("{e:#}");
            self.report_error("Review not saved", format!("{e:#}"));
            return false;
        }
        let summary = Summary::from(&*scan);
        self.prefs.last_scan.clone_from(&scan.id);
        self.catalog.scans.retain(|s| s.id != scan.id);
        self.catalog.scans.insert(0, summary);
        self.dirty_since = None;
        self.save_error.clear();
        true
    }

    pub(super) fn save_copy(&mut self) {
        let Some(mut copy) = self.scan.clone() else {
            return;
        };
        copy.id.clear();
        copy.revision = 0;
        copy.created.clear();
        match self.profile.save(&mut copy) {
            Err(e) => self.report_error("Could not save a copy", format!("{e:#}")),
            Ok(()) => {
                self.dirty_since = None;
                self.save_error.clear();
                self.prefs.last_scan.clone_from(&copy.id);
                self.remember(&copy);
                self.scan = Some(copy);
                self.notice = Notice::new("Saved your changes as a new scan.", theme::OK);
            }
        }
    }

    pub(super) fn refresh_catalog(&mut self) {
        let profile = self.profile.clone();
        if self.page == Page::Library && self.show_archived {
            self.start("Reading archived scans", move |_job| {
                profile.archived().map(Outcome::ArchiveList)
            });
            return;
        }
        self.start("Reading the library", move |_job| {
            profile.list().map(Outcome::History)
        });
    }

    pub(super) fn open_scan(&mut self, id: &str) {
        if self.busy() || self.draft.is_some() || !self.flush() {
            return;
        }
        let profile = self.profile.clone();
        let id = id.to_owned();
        self.player.pause();
        self.start("Opening scan", move |_job| {
            profile.load(&id).map(Box::new).map(Outcome::Opened)
        });
    }

    pub(super) fn locate_original(&mut self) {
        if self.busy() || self.draft.is_some() || !self.flush() {
            return;
        }
        let Some((index, clip)) = self.selected.zip(self.current()) else {
            return;
        };
        let previous = clip.source.clone();
        self.player.pause();
        if let Some(path) = rfd::FileDialog::new()
            .set_title(format!("Locate {}", label(&previous)))
            .add_filter("Video", media::EXTENSIONS)
            .pick_file()
        {
            self.dialog = Some(Dialog::Relink(index, previous, path));
        }
    }

    pub(super) fn relink(&mut self, index: usize, path: PathBuf) {
        if self.busy() || self.draft.is_some() || !self.flush() {
            return;
        }
        let (Some(tools), Some(scan)) = (self.tools.clone(), self.scan.clone()) else {
            return;
        };
        let profile = self.profile.clone();
        self.start("Locating recording", move |job| {
            work::relink(&profile, &tools, Box::new(scan), index, path, job)
        });
    }

    pub(super) fn archive(&mut self, id: &str, revision: u64) {
        if self.busy() || self.draft.is_some() || !self.flush() {
            return;
        }
        let profile = self.profile.clone();
        let id = id.to_owned();
        self.start("Archiving scan", move |job| {
            job.check()?;
            profile.archive(&id, revision)?;
            Ok(Outcome::Archived(id))
        });
    }

    pub(super) fn restore(&mut self, id: String, revision: u64) {
        let profile = self.profile.clone();
        self.start("Restoring scan", move |job| {
            job.check()?;
            profile.restore(&id, revision).map(Outcome::Restored)
        });
    }

    pub(super) fn import(&mut self, file: PathBuf) {
        let profile = self.profile.clone();
        self.start("Importing 0.9 history", move |job| {
            profile.import(&file, job).map(Outcome::Imported)
        });
    }

    pub(super) fn adopt(&mut self, scan: Scan, opened: bool) {
        if opened {
            self.clear_review();
            self.paths = scan.inputs.clone();
            let mut seen = HashSet::new();
            self.files = scan
                .clips
                .iter()
                .map(|c| c.source.clone())
                .filter(|path| seen.insert(path.clone()))
                .collect();
            if self.files.is_empty() {
                self.files = scan
                    .inputs
                    .iter()
                    .filter(|p| media::supported(p))
                    .cloned()
                    .collect();
            }
        }
        self.page = Page::Review;
        self.export_kept = true;
        self.inspector = if scan.clips.is_empty() {
            Inspector::Scan
        } else {
            Inspector::Details
        };
        self.draft = None;
        self.search.clear();
        self.kept_only = false;
        self.top_scores = false;
        self.prefs.last_scan.clone_from(&scan.id);
        self.remember(&scan);
        self.scan = Some(scan);
        self.selected = None;
        self.visible.clear();
        self.filter();
        if self.selected.is_none() {
            self.show_poster();
        }
        self.persist_settings();
    }

    pub(super) fn persist_settings(&mut self) {
        if self.preferences_error.is_empty()
            && self.smoke_frames.is_none()
            && let Err(error) = self.profile.save_preferences(&self.prefs)
        {
            self.report_error("Settings not saved", format!("{error:#}"));
        }
    }

    pub(super) fn filter(&mut self) {
        self.visible.clear();
        if let Some(scan) = &self.scan {
            let text = self.search.trim();
            self.visible
                .extend(scan.clips.iter().enumerate().filter_map(|(index, clip)| {
                    ((!self.kept_only || clip.keep) && clip.matches(text)).then_some(index)
                }));
            if self.top_scores {
                self.visible
                    .sort_by_key(|&index| std::cmp::Reverse(scan.clips[index].score));
            }
        }
        if !self.selected.is_some_and(|i| self.visible.contains(&i)) {
            self.selected = self.visible.first().copied();
            self.scroll_to_selection = true;
            self.show_poster();
        }
    }

    pub(super) fn select(&mut self, index: usize, scroll: bool) {
        if self.draft.is_some() || !self.visible.contains(&index) {
            return;
        }
        self.selected = Some(index);
        if self.inspector == Inspector::Scan {
            self.inspector = Inspector::Details;
        }
        self.scroll_to_selection = scroll;
        self.show_poster();
    }

    pub(super) fn step(&mut self, direction: isize) {
        if let Some(position) = self.visible.iter().position(|i| Some(*i) == self.selected)
            && let Some(index) = self.visible.get(position.saturating_add_signed(direction))
            && self.selected != Some(*index)
        {
            self.select(*index, true);
        }
    }

    pub(super) fn toggle_keep(&mut self, index: usize) {
        if self.reviewing_locked() || self.draft.is_some() {
            return;
        }
        if let Some(clip) = self
            .scan
            .as_mut()
            .and_then(|scan| scan.clips.get_mut(index))
        {
            clip.keep = !clip.keep;
            self.mark_dirty();
            if self.kept_only {
                self.filter();
            }
        }
    }

    pub(super) fn set_visible_keep(&mut self, keep: bool) {
        if self.reviewing_locked() || self.draft.is_some() {
            return;
        }
        if let Some(scan) = &mut self.scan {
            for i in &self.visible {
                scan.clips[*i].keep = keep;
            }
            self.mark_dirty();
            self.filter();
        }
    }

    pub(super) fn show_poster(&mut self) {
        self.scrubbing = None;
        self.player.clear();
        if let Some(clip) = self.video().cloned()
            && let Some(tools) = &self.tools
        {
            self.player.still(tools, &clip, clip.peak, &self.ctx);
            self.from_poster = true;
        }
    }

    pub(super) fn play_pause(&mut self) {
        if self.player.playing() {
            self.player.pause();
        } else if let Some(clip) = self.video().cloned() {
            let at = if self.from_poster {
                clip.start
            } else {
                self.player.position
            };
            self.seek(at, true);
        }
    }

    /// Preview the chosen stream in Export. A missing or excluded track
    /// must never cause another stream to play in its place.
    pub(super) fn preview_track(&self) -> Option<usize> {
        let media = &self.video()?.media;
        let scan_track = self
            .scan
            .as_ref()
            .map_or(self.prefs.detection.track, |s| s.settings.track);
        if self.inspector == Inspector::Export {
            let export = &self.prefs.export;
            if export.mute {
                return None;
            }
            if let Some(n) = export.audio_track {
                let track = usize::from(n.checked_sub(1)?);
                return (track < 32 && (track < media.audio_tracks || media.size_bytes == 0))
                    .then_some(track);
            }
        }
        (media.audio_tracks > 0).then_some(if scan_track < media.audio_tracks {
            scan_track
        } else {
            0
        })
    }

    pub(super) fn seek(&mut self, at: f64, play: bool) {
        if let Some(clip) = self.video().cloned()
            && let Some(tools) = &self.tools
        {
            self.from_poster = false;
            let at = at.clamp(clip.start, clip.end);
            if play && at < clip.end - 0.05 {
                let track = self.preview_track();
                self.player.play(tools, &clip, track, at, self.prefs.volume);
            } else {
                self.player.still(tools, &clip, at, &self.ctx);
                self.from_poster = at >= clip.end - 0.05;
            }
        }
    }

    pub(super) fn begin_manual(&mut self, use_source: bool) {
        if self.reviewing_locked() || self.draft.is_some() {
            return;
        }
        let base = if use_source {
            self.source.as_ref()
        } else {
            self.video()
        };
        if let Some(clip) = base.cloned() {
            let pos = if use_source {
                clip.peak
            } else {
                self.player.position
            };
            let duration = clip.media.duration;
            let mut video = clip;
            video.engine = MANUAL_ENGINE.into();
            video.original_range = None;
            video.start = 0.;
            video.end = duration;
            video.peak = pos.clamp(0., duration);
            let mut start = (pos - self.prefs.detection.before).max(0.);
            let mut end = (pos + self.prefs.detection.after).min(duration);
            if end - start < 0.1 {
                start = (pos - 3.).max(0.);
                end = (pos + 3.).min(duration);
            }
            self.draft = Some(Draft {
                video,
                start,
                end,
                editing: None,
                preview: None,
            });
            self.inspector = Inspector::Details;
            self.seek(pos, false);
        } else if let Some(path) = self.files.first() {
            self.manual_from(path.clone());
        } else {
            self.pick(false, false);
        }
    }

    pub(super) fn begin_trim(&mut self) {
        if self.reviewing_locked() || self.draft.is_some() {
            return;
        }
        let Some((index, mut video)) = self.selected.zip(self.current().cloned()) else {
            return;
        };
        let (start, end) = (video.start, video.end);
        let pos = self.player.position.clamp(start, end);
        video.original_range = Some(video.original());
        video.start = 0.;
        video.end = video.media.duration;
        self.draft = Some(Draft {
            video,
            start,
            end,
            editing: Some(index),
            preview: None,
        });
        self.expanded = false;
        self.inspector = Inspector::Details;
        self.seek(pos, false);
    }

    pub(super) fn set_boundary(&mut self, start: bool) {
        let Some(draft) = &mut self.draft else { return };
        let time = self.player.position.clamp(0., draft.video.media.duration);
        if start {
            draft.start = time;
        } else {
            draft.end = time;
        }
        if draft.preview.take().is_some() {
            self.seek(time, false);
        }
    }

    pub(super) fn toggle_range_preview(&mut self) {
        let Some(draft) = &mut self.draft else { return };
        if draft.preview.take().is_some() {
            self.seek(self.player.position, false);
        } else if draft.check().is_ok() {
            let mut range = draft.video.clone();
            range.start = draft.start;
            range.end = draft.end;
            range.peak = range.peak.clamp(range.start, range.end);
            let at = range.start;
            draft.preview = Some(range);
            self.seek(at, true);
        }
    }

    pub(super) fn manual_from(&mut self, source: PathBuf) {
        let Some(tools) = self.tools.clone() else {
            return;
        };
        self.start("Opening recording", move |job| {
            work::source(&tools, source, job)
                .map(Box::new)
                .map(Outcome::Source)
        });
    }

    pub(super) fn cancel_manual(&mut self) {
        self.draft = None;
        self.inspector = if self.current().is_some() {
            Inspector::Details
        } else {
            Inspector::Scan
        };
        self.show_poster();
    }

    pub(super) fn save_manual(&mut self) {
        if self.reviewing_locked() {
            return;
        }
        let Some(draft) = &self.draft else { return };
        if let Some(index) = draft.editing {
            let Some(clip) = self
                .scan
                .as_mut()
                .and_then(|scan| scan.clips.get_mut(index))
            else {
                return;
            };
            if let Err(e) = clip.set_range(draft.start, draft.end) {
                self.report_error("Check the start and end times", e);
                return;
            }
            self.draft = None;
            self.expanded = false;
            self.filter();
            self.show_poster();
            self.mark_dirty();
            if self.flush() {
                self.notice = Notice::new(
                    format!(
                        "Clip {:02} saved. Previous exports are unchanged.",
                        index + 1
                    ),
                    theme::OK,
                );
            }
            return;
        }
        let clip = scan::manual(
            draft.video.source.clone(),
            draft.video.media.clone(),
            draft.start,
            draft.end,
        );
        let mut clip = match clip {
            Ok(clip) => clip,
            Err(error) => {
                self.report_error("Check the start and end times", error);
                return;
            }
        };
        clip.peak = self.player.position.clamp(clip.start, clip.end);
        let scan = self.scan.get_or_insert_with(|| Scan {
            settings: self.prefs.detection.clone(),
            files: self.files.len().max(1),
            inputs: self.paths.clone(),
            backend: "Manual cuts".into(),
            ..Default::default()
        });
        let index = scan.clips.len();
        scan.clips.push(clip);
        self.draft = None;
        self.expanded = false;
        self.search.clear();
        self.kept_only = false;
        self.selected = Some(index);
        self.filter();
        self.select(index, true);
        self.mark_dirty();
        if self.flush() {
            self.notice = Notice::new("Manual cut saved to this scan.", theme::OK);
        }
    }

    pub(super) fn run_scan(&mut self, queue: bool) {
        if self.busy() && !queue || self.draft.is_some() || !self.flush() {
            return;
        }
        if let Err(e) = self.validate_request() {
            self.report_error("Check scan settings", e);
            return;
        }
        let missing = self
            .required()
            .into_iter()
            .filter(|p| !p.status(&self.profile).installed)
            .collect::<Vec<_>>();
        if !missing.is_empty() {
            self.dialog = Some(Dialog::Setup(missing));
            return;
        }
        let Some(tools) = self.tools.clone() else {
            self.dialog = Some(Dialog::Setup(vec![Package::Ffmpeg]));
            return;
        };
        let request = self.request();
        self.persist_settings();
        if queue {
            self.update_queue(|list| list.add(request).map(|_| ()), "Scan added to Queue");
            return;
        }
        self.player.pause();
        let profile = self.profile.clone();
        self.start(format!("Scanning {}", request.name()), move |job| {
            request
                .run(&profile, &tools, job)
                .map(Box::new)
                .map(Outcome::Scan)
        });
    }

    pub(super) fn update_queue(
        &mut self,
        edit: impl FnOnce(&mut List) -> Result<()>,
        message: &str,
    ) {
        let result = self
            .scheduler
            .queue
            .as_mut()
            .context("Open Queue for details")
            .and_then(|q| q.update(edit));
        match result {
            Ok(()) => {
                self.scheduler.problem.clear();
                self.notice = Notice::new(message, theme::OK);
            }
            Err(e) => self.report_error("Could not update queue", format!("{e:#}")),
        }
    }

    pub(super) fn configure(&mut self, packages: Vec<Package>, verify_only: bool) {
        let profile = self.profile.clone();
        let name = if verify_only {
            "Checking components"
        } else {
            "Installing components"
        };
        self.start(name, move |job| {
            work::setup(&profile, &packages, verify_only, job)
        });
    }

    pub(super) fn diagnostics(&mut self) {
        let Some(tools) = self.tools.clone() else {
            self.dialog = Some(Dialog::Setup(vec![Package::Ffmpeg]));
            return;
        };
        let profile = self.profile.clone();
        self.start("Checking hardware", move |job| {
            work::Hardware::inspect(&profile, &tools, job).map(Outcome::Checked)
        });
    }

    pub(super) fn output_folder(&mut self) -> bool {
        self.player.pause();
        let mut dialog = rfd::FileDialog::new().set_title("Choose an export folder");
        if self.prefs.export.folder.is_dir() {
            dialog = dialog.set_directory(&self.prefs.export.folder);
        }
        let Some(folder) = dialog.pick_folder() else {
            return false;
        };
        self.prefs.export.folder = folder;
        true
    }

    pub(super) fn export(&mut self, all_kept: bool) {
        if self.busy() || self.draft.is_some() || !self.flush() {
            return;
        }
        let Some(tools) = self.tools.clone() else {
            self.dialog = Some(Dialog::Setup(vec![Package::Ffmpeg]));
            return;
        };
        let Some(mut scan) = self.scan.clone() else {
            return;
        };
        let indices = export_indices(&scan, self.selected, all_kept);
        if indices.is_empty() {
            self.notice = Notice::new(
                "Choose a clip or keep one before exporting.",
                theme::CAUTION,
            );
            return;
        }
        if let Some(error) = indices
            .iter()
            .find_map(|&i| self.prefs.export.check_audio(&scan.clips[i]).err())
        {
            self.report_error("Check export audio", error);
            return;
        }
        if self.prefs.export.folder.as_os_str().is_empty() && !self.output_folder() {
            return;
        }
        let options = self.prefs.export.clone();
        if let Err(e) = options.validate().and_then(|()| {
            for &index in &indices {
                export::filename(&scan.clips[index], index + 1, &options)?;
            }
            Ok(())
        }) {
            self.report_error("Check export settings", e);
            return;
        }
        let profile = self.profile.clone();
        self.persist_settings();
        self.player.pause();
        self.start(
            format!("Exporting {}", count(indices.len(), "clip")),
            move |job| {
                let batch = export::batch(&tools, &profile, &mut scan, &indices, &options, job)?;
                Ok(Outcome::Export(Box::new(scan), batch))
            },
        );
    }

    pub(super) fn reveal(&mut self, folder: PathBuf) {
        if let Err(error) = open_folder(&folder) {
            self.report_error(&format!("Could not open {}", label(&folder)), error);
        }
    }
}

fn export_indices(scan: &Scan, selected: Option<usize>, all_kept: bool) -> Vec<usize> {
    if all_kept {
        scan.clips
            .iter()
            .enumerate()
            .filter_map(|(i, c)| c.keep.then_some(i))
            .collect()
    } else {
        selected
            .into_iter()
            .filter(|&i| i < scan.clips.len())
            .collect()
    }
}

fn open_folder(folder: &std::path::Path) -> Result<()> {
    ensure!(folder.is_dir(), "Folder missing. Check the drive and path.");
    let absolute = folder.canonicalize()?;
    let opener = if cfg!(windows) {
        "explorer.exe"
    } else if cfg!(target_os = "macos") {
        "open"
    } else {
        "xdg-open"
    };
    job::command(opener)
        .arg(human_path(&absolute))
        .spawn()
        .context("Could not start the file browser")?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use clipper_core::model::Clip;

    #[test]
    fn current_cut_and_whole_kept_set_are_distinct_even_in_a_search() {
        let scan = Scan {
            clips: [true, false, true]
                .into_iter()
                .map(|keep| Clip {
                    keep,
                    ..Default::default()
                })
                .collect(),
            ..Default::default()
        };
        assert_eq!(export_indices(&scan, Some(1), false), [1]);
        assert_eq!(export_indices(&scan, None, true), [0, 2]);
        assert!(export_indices(&scan, None, false).is_empty());
    }
}
