//! Preview is independent of scan/export jobs. Selecting a different clip drops
//! the previous pipes and their receivers, so late frames cannot replace it.
use anyhow::{Result, bail};
use clipper_core::{
    job::Stop,
    media::{Tools, check_source},
    model::Clip,
    preview::{self, AUDIO_HZ, CHANNELS, FPS, Picture},
};
use eframe::egui::{ColorImage, Context, TextureHandle, TextureOptions};
use rodio::{OutputStream, OutputStreamBuilder, Sink, Source};
use std::{
    sync::{
        Arc,
        atomic::{AtomicU64, Ordering},
        mpsc::{self, Receiver, SyncSender, TryRecvError, TrySendError},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

// The decoder may be faster than the player. Limit queued frames and audio,
// including when a window is occluded. A stopped producer always gets out.
fn deliver<T>(tx: &SyncSender<T>, mut data: T, stop: &Stop) -> Result<()> {
    loop {
        stop.check()?;
        match tx.try_send(data) {
            Ok(()) => return Ok(()),
            Err(TrySendError::Disconnected(_)) => bail!("Preview closed"),
            Err(TrySendError::Full(held)) => {
                data = held;
                thread::sleep(Duration::from_millis(4));
            }
        }
    }
}

// The device callback never waits for FFmpeg or for the UI. If it underruns,
// output a short silence and leave the source clock at the last real packet.
struct Sound {
    packets: Receiver<Vec<f32>>,
    current: std::vec::IntoIter<f32>,
    sample_count: u64,
    played: Arc<AtomicU64>,
    silence: usize,
}

impl Iterator for Sound {
    type Item = f32;
    fn next(&mut self) -> Option<f32> {
        if self.silence > 0 {
            self.silence -= 1;
            return Some(0.);
        }
        if let Some(sample) = self.current.next() {
            self.sample_count += 1;
            return Some(sample);
        }
        self.played.store(self.sample_count, Ordering::Relaxed);
        match self.packets.try_recv() {
            Ok(samples) => {
                self.current = samples.into_iter();
                self.next()
            }
            Err(TryRecvError::Empty) => {
                self.silence = (AUDIO_HZ / 200) as usize * CHANNELS as usize - 1;
                Some(0.)
            }
            Err(TryRecvError::Disconnected) => None,
        }
    }
}

impl Source for Sound {
    fn current_span_len(&self) -> Option<usize> {
        None
    }
    fn channels(&self) -> u16 {
        CHANNELS
    }
    fn sample_rate(&self) -> u32 {
        AUDIO_HZ
    }
    fn total_duration(&self) -> Option<Duration> {
        None
    }
}

struct Audio {
    sink: Sink,
    packets: Option<Receiver<Vec<f32>>>,
    played: Arc<AtomicU64>,
    last_update: Instant,
    offset: f64,
}

impl Audio {
    fn ready(&mut self) -> bool {
        let Some(rx) = self.packets.take() else {
            return true;
        };
        match rx.try_recv() {
            Ok(first) => {
                self.sink.pause();
                self.sink.append(Sound {
                    packets: rx,
                    current: first.into_iter(),
                    sample_count: 0,
                    played: self.played.clone(),
                    silence: 0,
                });
                true
            }
            Err(TryRecvError::Empty) => {
                self.packets = Some(rx);
                false
            }
            Err(TryRecvError::Disconnected) => true,
        }
    }

    fn seconds(&mut self, now: Instant) -> f64 {
        let n = self.played.load(Ordering::Relaxed);
        let elapsed = n as f64 / (f64::from(AUDIO_HZ) * f64::from(CHANNELS));
        if elapsed > self.offset {
            self.offset = elapsed;
            self.last_update = now;
        }
        // An audio track can end before the picture. Keep the remaining video
        // moving, even if the output device is disconnected during playback.
        let since = now.duration_since(self.last_update).as_secs_f64();
        if self.sink.empty() || since > 0.35 {
            self.offset + since
        } else {
            self.offset + since.min(0.02)
        }
    }
}

struct Streaming {
    from: f64,
    until: f64,
    frames: Receiver<Picture>,
    next: Option<Picture>,
    audio: Option<Audio>,
    errors: Receiver<(bool, String)>,
    started: Option<Instant>,
    requested: Instant,
}

#[derive(Default)]
pub struct Player {
    pub texture: Option<TextureHandle>,
    pub position: f64,
    pub error: String,
    pub sound_note: String,
    pub shown: u64,
    stop: Stop,
    poster: Option<Receiver<Result<ColorImage>>>,
    live: Option<Streaming>,
    device: Option<OutputStream>,
    workers: Vec<JoinHandle<()>>,
}

impl Drop for Player {
    fn drop(&mut self) {
        self.pause();
        for worker in self.workers.drain(..) {
            let _ = worker.join();
        }
    }
}

impl Player {
    pub fn playing(&self) -> bool {
        self.live.is_some()
    }

    pub fn loading(&self) -> bool {
        self.poster.is_some() || self.live.as_ref().is_some_and(|s| s.started.is_none())
    }

    pub fn pause(&mut self) {
        self.stop.cancel();
        self.poster = None;
        self.live = None;
        self.workers.retain(|worker| !worker.is_finished());
    }

    pub fn clear(&mut self) {
        self.pause();
        self.texture = None;
        self.position = 0.;
        self.shown = 0;
        self.error.clear();
        self.sound_note.clear();
    }

    pub fn still(&mut self, tools: &Tools, clip: &Clip, at: f64, ctx: &Context) {
        self.clear();
        let seek = at.clamp(clip.start, (clip.end - 0.07).max(clip.start));
        self.position = at.clamp(clip.start, clip.end);
        self.stop = Stop::default();
        let stop = self.stop.clone();
        let tools = tools.clone();
        let clip = clip.clone();
        let ctx = ctx.clone();
        let (tx, rx) = mpsc::channel();
        self.poster = Some(rx);
        self.workers.push(thread::spawn(move || {
            let result = (|| {
                check_source(&clip.source, &clip.media)?;
                let bytes = tools.frame(&clip.source, seek, &stop)?;
                let image = image::load_from_memory(&bytes)?.into_rgb8();
                Ok(ColorImage::from_rgb(
                    [image.width() as usize, image.height() as usize],
                    &image,
                ))
            })();
            if tx.send(result).is_ok() {
                ctx.request_repaint();
            }
        }));
    }

    fn output(&mut self) -> Result<Sink> {
        if self.device.is_none() {
            let mut device = OutputStreamBuilder::open_default_stream()?;
            device.log_on_drop(false);
            self.device = Some(device);
        }
        Ok(Sink::connect_new(self.device.as_ref().unwrap().mixer()))
    }

    pub fn play(&mut self, tools: &Tools, clip: &Clip, track: usize, at: f64, volume: f32) {
        self.pause();
        self.error.clear();
        self.sound_note.clear();
        self.shown = 0;
        let from = if at >= clip.end - 0.05 {
            clip.start
        } else {
            at.max(clip.start)
        };
        self.position = from;
        self.stop = Stop::default();
        let (vtx, frames) = mpsc::sync_channel(4);
        let (errors, rx) = mpsc::channel();
        let stop = self.stop.clone();
        let video_tools = tools.clone();
        let video_clip = clip.clone();
        let video_errors = errors.clone();
        self.workers.push(thread::spawn(move || {
            if let Err(e) = preview::video(&video_tools, &video_clip, from, &stop, |frame| {
                deliver(&vtx, frame, &stop)
            }) {
                let _ = video_errors.send((true, format!("{e:#}")));
            }
        }));
        let audio = if clip.media.audio_tracks > 0 {
            match self.output() {
                Ok(sink) => {
                    sink.set_volume(volume);
                    let (tx, packets) = mpsc::sync_channel(20);
                    let stop = self.stop.clone();
                    let tools = tools.clone();
                    let clip = clip.clone();
                    let track = track.min(clip.media.audio_tracks - 1);
                    self.workers.push(thread::spawn(move || {
                        if let Err(e) =
                            preview::audio(&tools, &clip, track, from, &stop, |packet| {
                                deliver(&tx, packet, &stop)
                            })
                        {
                            let _ = errors.send((false, format!("Audio unavailable: {e:#}")));
                        }
                    }));
                    Some(Audio {
                        sink,
                        packets: Some(packets),
                        played: Arc::default(),
                        last_update: Instant::now(),
                        offset: 0.,
                    })
                }
                Err(e) => {
                    self.sound_note = format!("No audio device: {e}");
                    None
                }
            }
        } else {
            self.sound_note = "No audio track".into();
            None
        };
        self.live = Some(Streaming {
            from,
            until: clip.end,
            frames,
            next: None,
            audio,
            errors: rx,
            started: None,
            requested: Instant::now(),
        });
    }

    // True only on natural completion. Error paths never trigger loop playback.
    pub fn update(&mut self, ctx: &Context, volume: f32) -> bool {
        if let Some(rx) = &self.poster {
            match rx.try_recv() {
                Ok(image) => {
                    self.poster = None;
                    match image {
                        Ok(frame) => self.upload(ctx, frame),
                        Err(e) => self.error = format!("{e:#}"),
                    }
                }
                Err(TryRecvError::Disconnected) => {
                    self.poster = None;
                    self.error = "Preview stopped. Select the clip again.".into();
                }
                Err(TryRecvError::Empty) => ctx.request_repaint_after(Duration::from_millis(60)),
            }
        }
        let Some(live) = self.live.as_mut() else {
            return false;
        };
        ctx.request_repaint_after(Duration::from_millis(12));
        while let Ok((fatal, text)) = live.errors.try_recv() {
            if fatal {
                self.error = text;
                self.pause();
                return false;
            }
            self.sound_note = text;
            live.audio = None;
        }
        if live.next.is_none() {
            live.next = live.frames.try_recv().ok();
        }
        let now = Instant::now();
        if live.started.is_none() {
            if live.requested.elapsed().as_secs() >= 20 {
                self.error = "Preview took too long. Try a different position.".into();
                self.pause();
                return false;
            }
            if live.next.is_none() || live.audio.as_mut().is_some_and(|a| !a.ready()) {
                return false;
            }
            live.started = Some(now);
            if let Some(sound) = &mut live.audio {
                sound.last_update = now;
                sound.sink.play();
            }
        }
        let elapsed = if let Some(sound) = live.audio.as_mut() {
            sound.sink.set_volume(volume);
            sound.seconds(now)
        } else {
            now.duration_since(live.started.unwrap()).as_secs_f64()
        };
        self.position = (live.from + elapsed).clamp(self.position, live.until);
        let due = ((self.position - live.from) * f64::from(FPS)) as u64;
        let mut latest = None;
        while live.next.as_ref().is_some_and(|p| p.number <= due) {
            latest = live.next.take();
            live.next = live.frames.try_recv().ok();
        }
        let finished = self.position >= live.until;
        if let Some(frame) = latest {
            self.upload(ctx, ColorImage::from_rgb(frame.size, &frame.rgb));
        }
        if finished {
            self.pause();
        }
        finished
    }

    fn upload(&mut self, ctx: &Context, frame: ColorImage) {
        self.shown += 1;
        if let Some(texture) = &mut self.texture {
            texture.set(frame, TextureOptions::LINEAR);
        } else {
            self.texture = Some(ctx.load_texture("Recording", frame, TextureOptions::LINEAR));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_short_underrun_never_blocks_or_advances_the_recording() {
        let (tx, rx) = mpsc::channel();
        let mut stream = Sound {
            packets: rx,
            current: vec![0.2, -0.25].into_iter(),
            sample_count: 0,
            played: Arc::default(),
            silence: 0,
        };
        assert_eq!(stream.next(), Some(0.2));
        assert_eq!(stream.next(), Some(-0.25));
        assert_eq!(stream.next(), Some(0.));
        tx.send(vec![0.7, -0.7]).unwrap();
        drop(tx);
        assert_eq!(stream.played.load(Ordering::Relaxed), 2);
        assert_eq!(stream.find(|v| *v != 0.), Some(0.7));
        assert_eq!(stream.next(), Some(-0.7));
        assert!(stream.next().is_none());
        assert_eq!(stream.played.load(Ordering::Relaxed), 4);
    }
}
