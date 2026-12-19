//! Child processes belong to one job. Stop never kills a different scan/player.
use anyhow::{Context, Result, bail, ensure};
use std::io::{Read, Write};
use std::process::{Child, ChildStdout, Command, Stdio};
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};
use std::thread;
use std::time::{Duration, Instant};
use tokio::runtime::Runtime;

pub fn runtime() -> Result<Runtime> {
    Ok(tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?)
}

/// Keep a single future across checks. On cancellation the pending network
/// operation is dropped, even when a server has stopped sending data.
pub fn wait<T>(runtime: &Runtime, stop: &Stop, work: impl Future<Output = Result<T>>) -> Result<T> {
    runtime.block_on(async {
        let mut task = std::pin::pin!(work);
        loop {
            stop.check()?;
            if let Ok(value) = tokio::time::timeout(Duration::from_millis(60), &mut task).await {
                stop.check()?;
                return value;
            }
        }
    })
}

#[derive(Clone, Default)]
pub struct Stop {
    flag: Arc<AtomicBool>,
    parent: Option<Arc<Stop>>,
}

impl Stop {
    pub fn cancel(&self) {
        self.flag.store(true, Ordering::Release);
    }
    pub fn cancelled(&self) -> bool {
        self.flag.load(Ordering::Acquire) || self.parent.as_ref().is_some_and(|p| p.cancelled())
    }
    pub fn check(&self) -> Result<()> {
        ensure!(!self.cancelled(), "Cancelled");
        Ok(())
    }
}

type Reporter = dyn Fn(f32, &str) + Send + Sync;

#[derive(Clone)]
pub struct Job {
    pub stop: Stop,
    report: Arc<Reporter>,
    offset: f32,
    weight: f32,
}

impl Default for Job {
    fn default() -> Self {
        Self::new(Stop::default(), |_, _| {})
    }
}

impl Job {
    pub fn new(stop: Stop, report: impl Fn(f32, &str) + Send + Sync + 'static) -> Self {
        Self {
            stop,
            report: Arc::new(report),
            offset: 0.,
            weight: 1.,
        }
    }
    pub fn progress(&self, fraction: f32, message: &str) {
        (self.report)(self.offset + self.weight * fraction.clamp(0., 1.), message)
    }
    pub fn part(&self, begin: f32, end: f32) -> Self {
        Self {
            offset: self.offset + self.weight * begin,
            weight: self.weight * (end - begin),
            ..self.clone()
        }
    }
    pub fn item(&self, index: usize, count: usize) -> Self {
        let n = count.max(1) as f32;
        self.part(index as f32 / n, (index + 1) as f32 / n)
    }
    pub fn check(&self) -> Result<()> {
        self.stop.check()
    }

    /// An interrupted part can be restarted without cancelling its parent.
    /// Cancelling the parent always propagates, including during a retry.
    pub(crate) fn interruptible(&self) -> Self {
        Self {
            stop: Stop {
                parent: Some(Arc::new(self.stop.clone())),
                ..Default::default()
            },
            ..self.clone()
        }
    }
}

pub fn command(exe: impl AsRef<std::ffi::OsStr>) -> Command {
    let mut cmd = Command::new(exe);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    cmd.stdin(Stdio::null());
    cmd
}

/// Windows can terminate a child in the loader, before it can write to stderr.
/// Preserve the actual status and offer a recovery step for optional AI tools.
pub(crate) fn runtime_hint(name: &str, code: Option<i32>) -> &'static str {
    if matches!(name, "llama-server.exe" | "whisper-cli.exe")
        && matches!(code.map(|c| c as u32), Some(0xc0000135 | 0xc0000139))
    {
        "Windows could not load a required DLL. Check the Microsoft Visual C++ x64 Redistributable (https://aka.ms/vc14/vc_redist.x64.exe), then verify the component in Hardware. "
    } else {
        ""
    }
}

/// Reap on cancellation, worker errors and unwinding, including the local AI server.
pub struct OwnedChild(pub Child);

impl Drop for OwnedChild {
    fn drop(&mut self) {
        if !matches!(self.0.try_wait(), Ok(Some(_))) {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
}

pub(crate) fn last_error(mut reader: impl Read) -> String {
    // Drivers often put the only useful diagnosis (e.g. a missing AMF DLL)
    // before a cascade of generic filter and muxer failures.
    let mut first = Vec::with_capacity(2048);
    let mut tail = Vec::with_capacity(16_384);
    let mut buf = [0u8; 8192];
    while let Ok(n) = reader.read(&mut buf) {
        if n == 0 {
            break;
        }
        if first.len() < 2048 {
            first.extend_from_slice(&buf[..n.min(2048 - first.len())]);
        }
        if tail.len() > 8192 {
            tail.drain(..tail.len() - 8192);
        }
        tail.extend_from_slice(&buf[..n]);
    }
    let text = String::from_utf8_lossy(&tail);
    let head = String::from_utf8_lossy(&first);
    let first = head
        .lines()
        .find(|s| !s.trim().is_empty())
        .unwrap_or_default();
    let mut lines: Vec<_> = text
        .lines()
        .rev()
        .filter(|s| !s.trim().is_empty() && *s != first)
        .take(3)
        .collect();
    if !first.is_empty() {
        lines.push(first);
    }
    let message = lines.into_iter().rev().collect::<Vec<_>>().join(" | ");
    if message.chars().count() <= 2048 {
        message
    } else {
        let beginning: String = message.chars().take(1024).collect();
        let end: Vec<_> = message.chars().rev().take(768).collect();
        format!(
            "{beginning} ... {}",
            end.into_iter().rev().collect::<String>()
        )
    }
}

/// Drain both pipes concurrently. The monitor can kill a blocked decoder even
/// when the data consumer is waiting for a frame that will never arrive.
pub fn stream<T: Send>(
    cmd: &mut Command,
    stop: &Stop,
    timeout: Duration,
    consume: impl FnOnce(ChildStdout) -> Result<T> + Send,
) -> Result<T> {
    stop.check()?;
    let name = std::path::Path::new(cmd.get_program())
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned();
    let start = Instant::now();
    let mut child = OwnedChild(
        cmd.stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .with_context(|| format!("Could not start {name}"))?,
    );
    let out = child.0.stdout.take().context("Missing output pipe")?;
    let err = child.0.stderr.take().context("Missing error pipe")?;
    thread::scope(|scope| {
        let errors = scope.spawn(move || last_error(err));
        let output = scope.spawn(move || consume(out));
        let status = loop {
            match child.0.try_wait() {
                Ok(Some(status)) => break Ok(status),
                Err(e) => break Err(e.into()),
                _ if stop.cancelled() => break Err(anyhow::anyhow!("Cancelled")),
                _ if start.elapsed() >= timeout => {
                    break Err(anyhow::anyhow!(
                        "{name} timed out after {}s",
                        timeout.as_secs()
                    ));
                }
                _ => thread::sleep(Duration::from_millis(15)),
            }
        };
        // Close the producer before joining either reader on all exit paths.
        drop(child);
        let message = errors
            .join()
            .map_err(|_| anyhow::anyhow!("Error reader stopped"))?;
        let value = output
            .join()
            .map_err(|_| anyhow::anyhow!("Media reader stopped"))?;
        let status = status?;
        stop.check()?;
        if !status.success() {
            let hint = runtime_hint(&name, status.code());
            bail!("{hint}{name} ({status}): {message}");
        }
        value
    })
}

pub fn capture(cmd: &mut Command, stop: &Stop, secs: u64, limit: usize) -> Result<Vec<u8>> {
    stream(cmd, stop, Duration::from_secs(secs), |out| {
        let mut bytes = Vec::new();
        out.take((limit + 1) as u64).read_to_end(&mut bytes)?;
        ensure!(
            bytes.len() <= limit,
            "Command output exceeded the allowed size"
        );
        Ok(bytes)
    })
}

pub fn run(cmd: &mut Command, stop: &Stop, secs: u64) -> Result<()> {
    stream(cmd, stop, Duration::from_secs(secs), |mut out| {
        std::io::copy(&mut out, &mut std::io::sink())?;
        Ok(())
    })
}

/// Persist settings only after serialization and a successful flush. The
/// temporary file lives on the same volume as the destination.
pub fn store(path: &std::path::Path, value: &impl serde::Serialize) -> Result<()> {
    store_limited(path, value, u64::MAX)
}

pub fn store_limited(
    path: &std::path::Path,
    value: &impl serde::Serialize,
    limit: u64,
) -> Result<()> {
    let dir = path.parent().context("Choose a folder for the file")?;
    std::fs::create_dir_all(dir)?;
    let mut temp = tempfile::NamedTempFile::new_in(dir)?;
    {
        let mut writer = std::io::BufWriter::new(&mut temp);
        serde_json::to_writer(&mut writer, value)?;
        writer.flush()?;
    }
    ensure!(
        temp.as_file().metadata()?.len() <= limit,
        "Record too large to save safely"
    );
    temp.as_file().sync_all()?;
    temp.persist(path)
        .with_context(|| format!("Saving {}", path.display()))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_runtime_hint_is_specific_to_ai_loader_failures() {
        let missing = Some(0xc0000135_u32 as i32);
        for name in ["llama-server.exe", "whisper-cli.exe"] {
            assert!(runtime_hint(name, missing).contains("Visual C++ x64"));
            assert!(runtime_hint(name, Some(0xc0000139_u32 as i32)).contains("Hardware"));
            assert!(runtime_hint(name, Some(1)).is_empty());
            assert!(runtime_hint(name, None).is_empty());
        }
        assert!(runtime_hint("ffmpeg.exe", missing).is_empty());
    }

    #[test]
    fn cancels_before_spawning() {
        let stop = Stop::default();
        stop.cancel();
        assert_eq!(
            run(&mut command("nonexistent"), &stop, 1)
                .unwrap_err()
                .to_string(),
            "Cancelled"
        );
    }
    #[test]
    fn error_tail_is_bounded() {
        let message = format!("missing driver\n{}\nimportant", "x".repeat(90_000));
        let tail = last_error(message.as_bytes());
        assert!(
            tail.starts_with("missing driver") && tail.ends_with("important") && tail.len() <= 2048
        );
    }

    #[test]
    fn subprocess_fixture() {
        if std::env::var_os("CLIPPER_TEST_BLOCK").is_some() {
            thread::sleep(Duration::from_secs(60));
        }
    }

    fn blocking_child() -> Command {
        let mut child = command(std::env::current_exe().unwrap());
        child
            .env("CLIPPER_TEST_BLOCK", "1")
            .args(["--exact", "job::tests::subprocess_fixture"]);
        child
    }

    #[test]
    fn stop_interrupts_a_blocked_reader_and_reaps_the_child() {
        let stop = Stop::default();
        let signal = stop.clone();
        let start = Instant::now();
        let trigger = thread::spawn(move || {
            thread::sleep(Duration::from_millis(100));
            signal.cancel();
        });
        let err = run(&mut blocking_child(), &stop, 30).unwrap_err();
        trigger.join().unwrap();
        assert_eq!(err.to_string(), "Cancelled");
        assert!(start.elapsed().as_secs() < 5);
    }

    #[test]
    fn timeout_interrupts_a_stalled_child() {
        let result = stream(
            &mut blocking_child(),
            &Stop::default(),
            Duration::from_millis(150),
            |mut out| {
                std::io::copy(&mut out, &mut std::io::sink())?;
                Ok(())
            },
        );
        assert!(result.unwrap_err().to_string().contains("timed out"));
    }
}
