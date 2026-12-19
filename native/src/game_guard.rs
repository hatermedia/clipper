//! Pause only our own director. The monitor also releases an idle model while
//! the scanner is working on the next file. A game starting during inference
//! interrupts the request, then retries that same window after the game exits.
use crate::job::{Job, Stop};
use anyhow::Result;
use std::{
    collections::HashMap,
    sync::{Arc, LazyLock, Mutex, MutexGuard},
    thread::{self, JoinHandle},
    time::Duration,
};
use sysinfo::{ProcessRefreshKind, ProcessesToUpdate, System};

fn game_name(name: &str) -> Option<String> {
    static TITLES: LazyLock<HashMap<String, String>> = LazyLock::new(|| {
        #[derive(serde::Deserialize)]
        struct Games {
            processes: HashMap<String, String>,
        }
        let games: Games =
            serde_json::from_str(include_str!("../../src/clipper/assets/game_titles.json"))
                .expect("bundled game process list");
        games.processes
    });
    let name = name.to_lowercase();
    TITLES.get(&name).cloned().or_else(|| {
        let title = name.strip_suffix("-win64-shipping.exe")?;
        (!title.is_empty()).then(|| title.to_string())
    })
}

/// Only process names are examined. No inventory, window titles or command
/// lines are stored or transmitted.
pub(crate) fn game_running() -> Option<String> {
    let mut system = System::new();
    system.refresh_processes_specifics(ProcessesToUpdate::All, true, ProcessRefreshKind::nothing());
    system
        .processes()
        .values()
        .find_map(|p| game_name(&p.name().to_string_lossy()))
}

#[derive(Default)]
struct State {
    game: Option<String>,
    active: Option<Stop>,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

struct Shared<T> {
    state: Mutex<State>,
    resource: Mutex<Option<T>>,
}

impl<T> Shared<T> {
    fn update(&self, game: Option<String>) {
        let pause = game.is_some();
        {
            let mut state = lock(&self.state);
            state.game = game;
            if pause && let Some(stop) = &state.active {
                stop.cancel();
            }
        }
        // Never wait for the in-flight request while holding the state lock.
        if pause {
            lock(&self.resource).take();
        }
    }
}

pub(crate) struct Guard<T> {
    shared: Arc<Shared<T>>,
    quit: Stop,
    monitor: Option<JoinHandle<()>>,
}

impl<T: Send + 'static> Guard<T> {
    pub fn new(enabled: bool) -> Self {
        Self::watch(enabled, game_running, Duration::from_secs(2))
    }

    fn watch(
        enabled: bool,
        detect: impl Fn() -> Option<String> + Send + 'static,
        interval: Duration,
    ) -> Self {
        let shared = Arc::new(Shared {
            state: Mutex::new(State::default()),
            resource: Mutex::new(None),
        });
        let quit = Stop::default();
        let monitor = enabled.then(|| {
            shared.update(detect());
            let shared = shared.clone();
            let quit = quit.clone();
            thread::spawn(move || {
                while !quit.cancelled() {
                    thread::park_timeout(interval);
                    if !quit.cancelled() {
                        shared.update(detect());
                    }
                }
            })
        });
        Self {
            shared,
            quit,
            monitor,
        }
    }

    pub fn release(&self) {
        lock(&self.shared.resource).take();
    }

    pub fn loaded(&self) -> bool {
        lock(&self.shared.resource).is_some()
    }

    pub fn run<R>(
        &self,
        job: &Job,
        mut work: impl FnMut(&mut Option<T>, &Job) -> Result<R>,
    ) -> Result<R> {
        let mut paused = None;
        loop {
            job.check()?;
            let attempt = job.interruptible();
            let game = {
                let mut state = lock(&self.shared.state);
                if state.game.is_none() {
                    state.active = Some(attempt.stop.clone());
                }
                state.game.clone()
            };
            if let Some(name) = game {
                if paused.as_ref() != Some(&name) {
                    job.progress(0., &format!("AI paused while {name} is running"));
                    paused = Some(name);
                }
                thread::sleep(Duration::from_millis(80));
                continue;
            }
            if paused.take().is_some() {
                job.progress(0., "Game closed. Resuming AI review");
            }
            let mut resource = lock(&self.shared.resource);
            let result = attempt.check().and_then(|()| work(&mut resource, &attempt));
            lock(&self.shared.state).active = None;
            job.check()?;
            if !attempt.stop.cancelled() {
                return result;
            }
            resource.take();
        }
    }
}

impl<T> Drop for Guard<T> {
    fn drop(&mut self) {
        self.quit.cancel();
        if let Some(monitor) = self.monitor.take() {
            monitor.thread().unpark();
            let _ = monitor.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        sync::atomic::{AtomicBool, Ordering},
        time::Instant,
    };

    #[test]
    fn knows_games_but_not_launchers_or_the_player() {
        assert_eq!(
            game_name("ROCKETLEAGUE.EXE").as_deref(),
            Some("Rocket League")
        );
        assert!(game_name("test-Win64-Shipping.exe").is_some());
        for name in [
            "steam.exe",
            "explorer.exe",
            "clipper-desktop.exe",
            "ffmpeg.exe",
        ] {
            assert!(game_name(name).is_none());
        }
    }

    #[test]
    fn interrupts_a_blocked_request_releases_the_model_and_retries() {
        let playing = Arc::new(AtomicBool::new(false));
        let seen = playing.clone();
        let guard = Guard::watch(
            true,
            move || seen.load(Ordering::Acquire).then(|| "Example".into()),
            Duration::from_millis(5),
        );
        let resumed = playing.clone();
        let job = Job::new(Stop::default(), move |_, message| {
            if message.contains("paused") {
                resumed.store(false, Ordering::Release);
            }
        });
        let mut attempts = 0;
        let answer = guard
            .run(&job, |model, part| {
                assert!(model.is_none());
                *model = Some("loaded");
                attempts += 1;
                if attempts == 1 {
                    playing.store(true, Ordering::Release);
                    let start = Instant::now();
                    while !part.stop.cancelled() && start.elapsed() < Duration::from_secs(3) {
                        thread::sleep(Duration::from_millis(2));
                    }
                    part.check()?;
                }
                Ok(42)
            })
            .unwrap();
        assert_eq!((answer, attempts), (42, 2));
        assert!(!job.stop.cancelled());
        assert!(guard.loaded());
        playing.store(true, Ordering::Release);
        let start = Instant::now();
        while guard.loaded() && start.elapsed() < Duration::from_secs(3) {
            thread::sleep(Duration::from_millis(2));
        }
        assert!(!guard.loaded());
    }

    #[test]
    fn cancelling_a_paused_scan_does_not_start_any_work() {
        let guard = Guard::<()>::watch(true, || Some("Example".into()), Duration::from_secs(10));
        let stop = Stop::default();
        let job = Job::new(stop.clone(), move |_, _| stop.cancel());
        let error = guard
            .run::<()>(&job, |_, _| panic!("should stay paused"))
            .unwrap_err();
        assert_eq!(error.to_string(), "Cancelled");
    }
}
