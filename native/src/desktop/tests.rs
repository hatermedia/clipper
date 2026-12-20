//! Drive the actual workbench with egui input. The harness has no OS window,
//! audio device, file chooser or network traffic. Hit targets come from the
//! same accessibility tree exposed to assistive software.
use super::*;
use clap::Parser;
use clipper_core::model::Media;
use egui::{
    Event, Key, Modifiers, PointerButton, Pos2, RawInput, Rect,
    accesskit::{Node, Role, TreeUpdate},
    pos2, vec2,
};

struct Screen {
    app: Workbench,
    ctx: Context,
    time: f64,
    _dir: tempfile::TempDir,
}

impl Screen {
    fn review() -> Self {
        let dir = tempfile::tempdir().unwrap();
        let profile = Profile::isolated(dir.path().to_owned());
        let ctx = Context::default();
        ctx.enable_accesskit();
        let args = Args::try_parse_from(["clipper-desktop", "--smoke-test"]).unwrap();
        let mut app = Workbench::new(&ctx, profile, args);
        app.tools = None;
        let mut scan = Scan {
            inputs: vec!["practice.mp4".into()],
            files: 1,
            backend: "Quick scan".into(),
            clips: (0..8)
                .map(|i| {
                    let start = f64::from(i * 10);
                    Clip {
                        source: "practice.mp4".into(),
                        media: Media {
                            duration: 90.,
                            width: 1280,
                            height: 720,
                            audio_tracks_known: true,
                            ..Default::default()
                        },
                        start,
                        peak: start + 2.,
                        end: start + 6.,
                        reason: format!("Marker {i}"),
                        engine: "Quick scan".into(),
                        keep: true,
                        ..Default::default()
                    }
                })
                .collect(),
            ..Default::default()
        };
        app.profile.save(&mut scan).unwrap();
        app.adopt(scan, true);
        let mut screen = Self {
            app,
            ctx,
            time: 0.,
            _dir: dir,
        };
        screen.frame(vec![]);
        screen.frame(vec![]);
        screen
    }

    fn frame(&mut self, events: Vec<Event>) -> TreeUpdate {
        self.time += 1. / 30.;
        let input = RawInput {
            screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(1040., 720.))),
            time: Some(self.time),
            modifiers: events
                .iter()
                .find_map(|e| match e {
                    Event::Key { modifiers, .. } => Some(*modifiers),
                    _ => None,
                })
                .unwrap_or_default(),
            events,
            ..Default::default()
        };
        self.ctx
            .run(input, |ctx| self.app.draw(ctx))
            .platform_output
            .accesskit_update
            .unwrap()
    }

    fn key(&mut self, key: Key, modifiers: Modifiers) -> TreeUpdate {
        let event = |pressed| Event::Key {
            key,
            physical_key: None,
            pressed,
            repeat: false,
            modifiers,
        };
        self.frame(vec![event(true)]);
        self.frame(vec![event(false)])
    }

    fn pointer(&mut self, from: Pos2, to: Pos2) {
        let button = |pressed, pos| Event::PointerButton {
            pos,
            button: PointerButton::Primary,
            pressed,
            modifiers: Modifiers::NONE,
        };
        self.frame(vec![Event::PointerMoved(from)]);
        self.frame(vec![button(true, from)]);
        if from != to {
            self.frame(vec![Event::PointerMoved(to)]);
            self.frame(vec![]);
        }
        self.frame(vec![button(false, to)]);
        self.frame(vec![]);
    }

    fn click(&mut self, name: &str) {
        let tree = self.frame(vec![]);
        let bounds = widget(&tree, name).bounds().unwrap();
        let center = pos2(
            bounds.x0.midpoint(bounds.x1) as f32,
            bounds.y0.midpoint(bounds.y1) as f32,
        );
        self.pointer(center, center);
    }

    fn finish_task(&mut self) {
        let deadline = Instant::now() + Duration::from_secs(5);
        while self.app.busy() {
            assert!(Instant::now() < deadline, "Worker did not finish");
            self.app.advance();
            std::thread::yield_now();
        }
        self.frame(vec![]);
    }
}

fn widget<'a>(tree: &'a TreeUpdate, prefix: &str) -> &'a Node {
    let mut nodes = tree.nodes.iter().map(|(_, node)| node);
    nodes
        .clone()
        .find(|n| n.label() == Some(prefix))
        .or_else(|| {
            nodes
                .clone()
                .find(|n| n.role() == Role::ComboBox && n.value() == Some(prefix))
        })
        .or_else(|| nodes.find(|n| n.label().is_some_and(|name| name.starts_with(prefix))))
        .unwrap_or_else(|| panic!("Missing control: {prefix}"))
}

#[test]
fn accessible_rows_select_without_playing_and_keep_has_a_separate_target() {
    let mut screen = Screen::review();
    let tree = screen.frame(vec![]);
    assert_eq!(widget(&tree, "Clip 2:").role(), Role::Button);
    assert_eq!(widget(&tree, "Keep clip 2").role(), Role::CheckBox);
    assert!(widget(&tree, "Keep clip 4").bounds().unwrap().y1 <= 675.);
    screen.click("Clip 2:");
    assert_eq!(screen.app.selected, Some(1));
    assert!(!screen.app.player.playing());
    screen.click("Keep clip 1");
    assert_eq!(screen.app.selected, Some(1));
    assert_eq!(screen.app.scan.as_ref().unwrap().kept(), 7);
    screen.key(Key::K, Modifiers::NONE);
    assert!(!screen.app.current().unwrap().keep);
    screen.key(Key::ArrowDown, Modifiers::NONE);
    assert_eq!(screen.app.selected, Some(2));
    let after = screen.frame(vec![]);
    for i in 1..=4 {
        let name = format!("Keep clip {i}");
        assert_eq!(
            widget(&tree, &name).bounds(),
            widget(&after, &name).bounds()
        );
    }
}

#[test]
fn shortcuts_yield_to_search_and_never_toggle_hidden_clips() {
    let mut screen = Screen::review();
    screen.key(Key::F, Modifiers::COMMAND);
    assert!(screen.ctx.wants_keyboard_input());
    screen.frame(vec![
        Event::Key {
            key: Key::K,
            physical_key: None,
            pressed: true,
            repeat: false,
            modifiers: Modifiers::NONE,
        },
        Event::Text("k".into()),
    ]);
    assert_eq!(screen.app.search, "k");
    assert_eq!(screen.app.scan.as_ref().unwrap().kept(), 8);
    screen.frame(vec![Event::Text("zz".into())]);
    assert_eq!(screen.app.selected, None);
    assert!(screen.app.visible.is_empty());
    screen.click("Clear filters");
    assert_eq!(screen.app.selected, Some(0));
    screen.key(Key::E, Modifiers::COMMAND);
    assert_eq!(screen.app.inspector, Inspector::Export);
    screen.key(Key::F1, Modifiers::NONE);
    assert_eq!(screen.app.page, Page::Help);
    screen.key(Key::Escape, Modifiers::NONE);
    assert_eq!(screen.app.page, Page::Review);
}

#[test]
fn resized_exports_offer_a_framing_preview_without_changing_the_review() {
    let mut screen = Screen::review();
    screen.app.prefs.export.format = clipper_core::model::Format::Vertical;
    screen.key(Key::E, Modifiers::COMMAND);
    assert!(screen.app.preview_framing);
    screen.click("Preview framing");
    assert!(!screen.app.preview_framing);
    screen.click("Preview framing");
    assert!(screen.app.preview_framing);
    assert_eq!(screen.app.selected, Some(0));
    assert_eq!(screen.app.scan.as_ref().unwrap().kept(), 8);
    assert!(screen.app.dirty_since.is_none());
}

#[test]
fn export_audio_previews_the_selected_track_and_blocks_missing_tracks() {
    let mut screen = Screen::review();
    for clip in &mut screen.app.scan.as_mut().unwrap().clips {
        clip.media.audio_tracks = 2;
        clip.media.size_bytes = 1234;
    }
    screen.app.prefs.export.format = clipper_core::model::Format::H264;
    screen.app.prefs.export.subtitles = true;
    screen.key(Key::E, Modifiers::COMMAND);
    assert_eq!(screen.app.preview_track(), Some(0));
    screen.click("All audio tracks");
    screen.click("Track 2 only");
    assert_eq!(screen.app.prefs.export.audio_track, Some(2));
    assert!(!screen.app.prefs.export.subtitles);
    assert_eq!(screen.app.preview_track(), Some(1));
    screen.app.scan.as_mut().unwrap().clips[0]
        .media
        .audio_tracks = 1;
    let tree = screen.frame(vec![]);
    assert_eq!(screen.app.preview_track(), None);
    assert!(widget(&tree, "Export 8 kept").is_disabled());
    screen.click("Clip 2:");
    assert_eq!(screen.app.preview_track(), Some(1));
    screen.click("Current clip");
    assert!(!widget(&screen.frame(vec![]), "Export current clip").is_disabled());
    screen.click("Track 2 only");
    screen.click("No audio");
    assert_eq!(screen.app.preview_track(), None);
    assert!(screen.app.prefs.export.mute);
    assert!(screen.app.prefs.export.audio_track.is_none());
    screen.click("Clip");
    assert_eq!(screen.app.preview_track(), Some(0));
    assert_eq!(screen.app.scan.as_ref().unwrap().settings.track, 0);
    assert!(screen.app.dirty_since.is_none());
}

#[test]
fn preview_never_replaces_the_selected_scan_track_with_the_first_stream() {
    let mut screen = Screen::review();
    let scan = screen.app.scan.as_mut().unwrap();
    scan.settings.track = 1;
    for clip in &mut scan.clips {
        clip.media.audio_tracks = 1;
        clip.media.size_bytes = 42_000;
    }
    assert_eq!(screen.app.preview_track(), None);
    screen.key(Key::E, Modifiers::COMMAND);
    assert_eq!(screen.app.preview_track(), None);
    // Show transport controls for one frame, without starting a decoder.
    screen.app.tools = Some(clipper_core::media::Tools {
        ffmpeg: "ffmpeg".into(),
        ffprobe: "ffprobe".into(),
    });
    assert!(widget(&screen.frame(vec![]), "Silent").is_disabled());
    screen.app.tools = None;
    let scan = screen.app.scan.as_mut().unwrap();
    scan.imported = true;
    scan.clips[0].media.audio_tracks_known = false;
    assert_eq!(screen.app.preview_track(), Some(1));
    screen.click("All audio tracks");
    screen.click("Track 3 only");
    assert_eq!(screen.app.preview_track(), Some(2));
    assert!(widget(&screen.frame(vec![]), "Export 8 kept").is_disabled());
    screen.click("Current clip");
    assert!(!widget(&screen.frame(vec![]), "Export current clip").is_disabled());
    screen.click("Clip 2:");
    assert_eq!(screen.app.preview_track(), None);
    assert!(widget(&screen.frame(vec![]), "Export current clip").is_disabled());
}

#[test]
fn audio_only_opening_is_explained_and_cannot_be_saved_as_a_cut() {
    let mut screen = Screen::review();
    screen.app.scan.as_mut().unwrap().clips[0].media.video_start = Some(3.);
    screen.click("Trim clip");
    screen.app.tools = Some(Tools {
        ffmpeg: "ffmpeg".into(),
        ffprobe: "ffprobe".into(),
    });
    screen.app.player.before_picture = Some(3.);
    screen.app.player.position = 2.5;
    let tree = screen.key(Key::O, Modifiers::NONE);
    assert!(widget(&tree, "Save trim").is_disabled());
    assert!(widget(&tree, "Play range").is_disabled());
    assert!(tree.nodes.iter().any(|(_, node)| {
        node.value()
            .is_some_and(|v| v.contains("Before the first picture"))
    }));
    screen.key(Key::S, Modifiers::COMMAND);
    assert!(screen.app.draft.is_some());
    assert_eq!(screen.app.current().unwrap().end, 6.);
    screen.app.player.position = 3.5;
    let tree = screen.key(Key::O, Modifiers::NONE);
    assert!(!widget(&tree, "Save trim").is_disabled());
    assert!(!widget(&tree, "Play range").is_disabled());
}

#[test]
fn trim_edit_previews_the_range_and_preserves_notes_history_and_keep_state() {
    let mut screen = Screen::review();
    let scan = screen.app.scan.as_mut().unwrap();
    let id = scan.id.clone();
    let clip = &mut scan.clips[0];
    let original = clip.range();
    clip.note = "final round".into();
    clip.keep = false;
    clip.exports.push("first.mp4".into());
    screen.click("Trim clip");
    assert_eq!(screen.app.draft.as_ref().unwrap().editing, Some(0));
    screen.app.player.position = 3.;
    let invalid = screen.key(Key::I, Modifiers::NONE);
    assert!(widget(&invalid, "Save trim").is_disabled());
    screen.key(Key::S, Modifiers::COMMAND);
    assert!(screen.app.draft.is_some());
    assert_eq!(screen.app.current().unwrap().range(), original);
    screen.app.player.position = 1.;
    screen.key(Key::I, Modifiers::NONE);
    screen.app.player.position = 4.5;
    screen.key(Key::O, Modifiers::NONE);
    screen.app.toggle_range_preview();
    let range = screen.app.video().unwrap().range();
    assert_eq!((range.start, range.peak, range.end), (1., 2., 4.5));
    screen.app.toggle_range_preview();
    assert_eq!(screen.app.video().unwrap().end, 90.);
    screen.click("Save trim");
    assert!(screen.app.draft.is_none());
    assert_eq!(screen.app.selected, Some(0));
    let saved = screen.app.profile.load(&id).unwrap();
    assert_eq!(saved.clips.len(), 8);
    let trimmed = &saved.clips[0];
    assert_eq!(trimmed.range(), range);
    assert_eq!(trimmed.original_range, Some(original));
    assert_eq!(trimmed.note, "final round");
    assert!(!trimmed.keep);
    assert_eq!(trimmed.exports, [PathBuf::from("first.mp4")]);
    screen.key(Key::T, Modifiers::NONE);
    screen.click("Reset range");
    screen.click("Cancel");
    assert_eq!(screen.app.current().unwrap().range(), range);
    screen.key(Key::T, Modifiers::NONE);
    screen.click("Reset range");
    screen.key(Key::S, Modifiers::COMMAND);
    let reset = screen.app.profile.load(&id).unwrap();
    assert_eq!(reset.clips[0].range(), original);
    assert!(reset.clips[0].original_range.is_none());
}

#[test]
fn focus_moves_by_tab_and_activates_a_named_destination() {
    let mut screen = Screen::review();
    let mut visited = vec![];
    for _ in 0..12 {
        let tree = screen.key(Key::Tab, Modifiers::NONE);
        if let Some((_, node)) = tree.nodes.iter().find(|(id, _)| *id == tree.focus)
            && let Some(name) = node.label()
        {
            visited.push(name.to_owned());
            if name == "Queue" {
                screen.key(Key::Enter, Modifiers::NONE);
                assert_eq!(screen.app.page, Page::Queue);
                return;
            }
        }
    }
    panic!("Queue unreachable from Tab: {visited:?}");
}

#[test]
fn both_resizers_follow_pointer_drags_and_protect_review_space() {
    let mut screen = Screen::review();
    assert_eq!(screen.app.prefs.inspector_width, 318.);
    screen.pointer(pos2(318., 250.), pos2(411., 250.));
    assert!((407. ..=415.).contains(&screen.app.prefs.inspector_width));
    let divider = screen.app.prefs.inspector_width;
    screen.pointer(pos2(divider, 250.), pos2(840., 250.));
    assert!((433. ..=434.).contains(&screen.app.prefs.inspector_width));
    let initial = screen.app.prefs.viewer_fraction;
    // At 1040 x 720 the default viewer bottom is 388 with a 48 point
    // transport bar. Drag on the visible grip directly below that bar.
    screen.pointer(pos2(736., 440.), pos2(736., 394.));
    assert!(screen.app.prefs.viewer_fraction < initial - 0.05);
}

#[test]
fn stale_review_remains_recoverable_until_a_copy_is_saved() {
    let mut screen = Screen::review();
    let mut newer = screen.app.scan.clone().unwrap();
    newer.clips[0].note = "a separate window".into();
    screen.app.profile.save(&mut newer).unwrap();
    screen.app.toggle_keep(0);
    screen.app.navigate(Page::Help);
    assert_eq!(screen.app.page, Page::Review);
    assert!(!screen.app.save_error.is_empty());
    assert!(screen.app.dirty_since.is_some());
    screen.click("Save a copy");
    assert!(screen.app.save_error.is_empty());
    let saved = screen.app.scan.as_ref().unwrap();
    assert_ne!(newer.id, saved.id);
    assert!(!screen.app.profile.load(&saved.id).unwrap().clips[0].keep);
    let original = screen.app.profile.load(&newer.id).unwrap();
    assert!(original.clips[0].keep);
    assert_eq!(original.clips[0].note, "a separate window");
}

#[test]
fn archive_checks_the_displayed_revision_and_restore_recovers_the_review() {
    let mut screen = Screen::review();
    screen.app.navigate(Page::Library);
    screen.finish_task();
    screen.click("Archive");
    let mut other = screen.app.scan.clone().unwrap();
    other.clips[0].note = "Added during confirmation".into();
    screen.app.profile.save(&mut other).unwrap();
    screen.click("Move to archive");
    screen.finish_task();
    assert!(screen.app.notice.title.contains("another window"));
    assert_eq!(screen.app.profile.list().unwrap().scans.len(), 1);
    screen.click("Refresh");
    screen.finish_task();
    screen.click("Archive");
    screen.click("Move to archive");
    screen.finish_task();
    assert!(screen.app.catalog.scans.is_empty());
    assert!(screen.app.scan.is_none());
    screen.click("Archived");
    screen.finish_task();
    assert_eq!(screen.app.archived.scans.len(), 1);
    screen.click("Restore");
    screen.finish_task();
    assert!(screen.app.archived.scans.is_empty());
    screen.click("Archived");
    screen.finish_task();
    screen.click("Open");
    screen.finish_task();
    assert_eq!(screen.app.page, Page::Review);
    assert_eq!(
        screen.app.current().unwrap().note,
        "Added during confirmation"
    );
}

#[test]
fn cancelled_queue_entry_can_retry_while_paused_without_replacing_review() {
    let mut screen = Screen::review();
    let id = screen.app.scan.as_ref().unwrap().id.clone();
    let request = screen.app.request();
    let queue = screen.app.scheduler.queue.as_mut().unwrap();
    let entry = queue.update(|q| q.add(request)).unwrap();
    queue.take_next().unwrap().unwrap();
    screen
        .app
        .complete("Test", Some(entry), true, Err(anyhow::anyhow!("Cancelled")));
    screen.app.navigate(Page::Queue);
    screen.frame(vec![]);
    screen.click("Pause queue");
    screen.click("Retry");
    let queue = screen.app.scheduler.queue.as_mut().unwrap();
    assert!(queue.list.paused);
    assert_eq!(queue.list.entries[0].state, State::Waiting);
    assert!(queue.take_next().unwrap().is_none());
    screen.click("Resume queue");
    assert!(screen.app.scheduler.enabled());
    assert_eq!(screen.app.scan.as_ref().unwrap().id, id);
}

#[test]
fn locating_a_moved_recording_checks_every_cut_and_keeps_the_old_review() -> Result<()> {
    let tools = match Tools::locate() {
        Ok(tools) => tools,
        Err(e) if std::env::var_os("CLIPPER_MEDIA_TESTS").is_some() => return Err(e),
        Err(_) => return Ok(()),
    };
    let dir = tempfile::tempdir()?;
    let profile = Profile::isolated(dir.path().join("library"));
    let job = Job::default();
    let old = dir.path().join("race.mp4");
    let moved = dir.path().join("new location.mp4");
    let broken = dir.path().join("unfinished.mp4");
    std::fs::write(&broken, b"not yet a recording")?;
    let failure = work::Inputs::inspect(
        &tools,
        vec![broken.clone()],
        &Default::default(),
        PathBuf::new(),
        &job,
    );
    assert!(
        failure
            .err()
            .unwrap()
            .to_string()
            .contains("Could not read")
    );
    let mut cmd = tools.ff();
    cmd.args([
        "-f",
        "lavfi",
        "-i",
        "color=blue:size=320x180:rate=12:duration=3",
        "-c:v",
        "libx264",
        "-threads",
        "2",
    ]);
    clipper_core::job::run(cmd.arg(&old), &job.stop, 30)?;
    let mut clip = work::source(&tools, old.canonicalize()?, &job)?;
    clip.note = "Keep the ending".into();
    let sibling = dir.path().join("second recording");
    std::fs::create_dir(&sibling)?;
    let alias = sibling.join("../race.mp4");
    let other = Clip {
        source: sibling.join("race.mp4"),
        ..clip.clone()
    };
    let mut original = Scan {
        inputs: vec![old.clone(), other.source.clone(), alias.clone()],
        files: 2,
        clips: vec![
            Clip {
                source: alias,
                ..clip.clone()
            },
            other.clone(),
            clip,
        ],
        ..Default::default()
    };
    profile.save(&mut original)?;
    std::fs::rename(&old, &moved)?;
    let try_path = |scan: Scan, path| work::relink(&profile, &tools, Box::new(scan), 2, path, &job);
    assert!(try_path(original.clone(), old.clone()).is_err());
    assert!(try_path(original.clone(), broken).is_err());
    for case in 0..4 {
        let mut mismatch = original.clone();
        // Catch a mismatch on a related cut, even when the selected one matches.
        let media = &mut mismatch.clips[0].media;
        match case {
            0 => media.width += 1,
            1 => media.height += 1,
            2 => media.size_bytes += 1,
            _ => media.duration += 1.,
        }
        assert!(
            try_path(mismatch, moved.clone())
                .err()
                .unwrap()
                .to_string()
                .contains("does not match")
        );
    }
    assert_eq!(profile.list()?.scans.len(), 1);
    let Outcome::Relinked(copy, selected) = try_path(original.clone(), moved.clone())? else {
        panic!("Expected a relinked scan")
    };
    assert_eq!(selected, 2);
    assert_ne!(copy.id, original.id);
    assert_eq!(profile.list()?.scans.len(), 2);
    let loaded = profile.load(&copy.id)?;
    assert_eq!(loaded.inputs, [moved.canonicalize()?, other.source.clone()]);
    assert_eq!(loaded.clips[1].source, other.source);
    for index in [0, 2] {
        let cut = &loaded.clips[index];
        assert_eq!(cut.note, "Keep the ending");
        assert_eq!(cut.source, moved.canonicalize()?);
        clipper_core::media::check_source(&cut.source, &cut.media)?;
    }
    let preserved = profile.load(&original.id)?;
    assert_eq!(preserved.inputs[0], old);
    assert_eq!(preserved.clips[2].source, original.clips[2].source);
    Ok(())
}

#[test]
fn an_export_history_conflict_keeps_paths_available_for_recovery() {
    let mut screen = Screen::review();
    let mut edited = screen.app.scan.clone().unwrap();
    let original_id = edited.id.clone();
    let path = PathBuf::from("clips/exported.mp4");
    edited.clips[0].exports.push(path.clone());
    let message = "This scan changed in another window.";
    let report = clipper_core::export::Batch {
        outputs: vec![clipper_core::export::Output {
            path: path.clone(),
            encoder: "copy".into(),
            duration: 7.64,
            warning: String::new(),
            subtitles: None,
        }],
        warnings: vec![message.into()],
        history_error: Some(message.into()),
        ..Default::default()
    };
    screen.app.complete(
        "Export",
        None,
        false,
        Ok(Outcome::Export(Box::new(edited), report)),
    );
    assert!(screen.app.save_error.contains("Export history"));
    assert!(
        screen
            .app
            .notice
            .details
            .iter()
            .any(|line| { line.contains("copy · 7.64 s") && line.contains("exported.mp4") })
    );
    assert!(screen.app.dirty_since.is_some());
    screen.click("Save a copy");
    assert!(screen.app.save_error.is_empty());
    let saved = screen
        .app
        .profile
        .load(&screen.app.prefs.last_scan)
        .unwrap();
    assert_ne!(saved.id, original_id);
    assert_eq!(saved.clips[0].exports, [path]);
    assert!(
        screen.app.profile.load(&original_id).unwrap().clips[0]
            .exports
            .is_empty()
    );
}
