from __future__ import annotations

import errno
import json
import math
import os
import subprocess
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Sequence

from .config import (
    Cancelled,
    ClipperError,
    FFmpegBinaries,
    FFmpegNotFound,
    find_ffmpeg,
)
from .models import ClipWindow, MediaInfo


class FFmpegError(ClipperError):
    """Raised when an ffmpeg/ffprobe command fails."""


_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
# Invalidate cached thumbnails and model readings made with the old picture
# geometry, automatic audio stream selection or unaligned audio clock.
MEDIA_SAMPLE_VERSION = "media-v3"
_AUDIO_SYNC = "aresample=async=1000:first_pts=0"
_LAST_PROXY_BACKEND = ""
_ACTIVE_PROCS: set[subprocess.Popen] = set()
_ACTIVE_LOCK = threading.Lock()
_CANCEL_POLL_SECONDS = 0.25
_HARDLINK_UNSUPPORTED = {
    getattr(errno, name)
    for name in ("EPERM", "EOPNOTSUPP", "ENOTSUP", "EXDEV", "EMLINK", "ENOSYS")
    if hasattr(errno, name)
}


def _discard(path: Path) -> None:
    """Remove a partial output this process owns; never raise on cleanup."""

    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _temp_sibling(path: Path) -> Path:
    """A private, same-directory temp path that keeps the real extension.

    The random middle segment keeps concurrent jobs from sharing an output
    file, and the trailing ``.mp4``/``.jpg``/... lets ffmpeg infer the same
    container it was asked to produce.
    """

    return path.with_name(f".{path.stem}.{os.urandom(8).hex()}.part{path.suffix}")


def entry_exists(path: Path | str) -> bool:
    """True when any directory entry occupies *path*, dangling links included.

    ``Path.exists`` follows the final component, so a dangling symlink or a
    directory junction whose target is missing reads as free even though
    publishing there is guaranteed to fail (or to resolve somewhere else).
    Allocation decisions must ask whether the *name* is taken, not whether it
    currently opens.
    """

    return os.path.lexists(os.fspath(path))


def output_entry(path: Path | str) -> Path:
    """Canonicalize *path*'s parent and keep its basename as a new entry.

    Only the destination folder is trusted. Resolving the whole path would
    follow a pre-existing final symlink/junction to a different directory, and
    the later ``mkdir``/publish would then run there instead of inside the
    folder the caller validated. The final component is always treated as a
    name about to be claimed, never as a path to re-resolve.
    """

    candidate = Path(path).expanduser()
    if not candidate.name or candidate.name in {".", ".."}:
        # A drive root, ``/`` or dot path has no entry to claim; it is a folder.
        return candidate.resolve()
    return candidate.parent.resolve() / candidate.name


def _terminate_owned(proc: subprocess.Popen, grace: float = 2.0) -> None:
    """Terminate one child we spawned, escalating to kill; never use a raw PID."""

    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=grace)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=grace)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _collect(proc: subprocess.Popen, timeout: float = 5.0) -> tuple[str, str]:
    """Drain a stopped child's pipes without blocking forever."""

    try:
        return proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            return proc.communicate(timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return "", ""
    except (OSError, ValueError):
        return "", ""


_LOG_TAIL_CHARS = 64 * 1024


def _drain_bounded(pipe, limit: int = _LOG_TAIL_CHARS) -> str:
    """Read a child pipe to EOF, keeping only a bounded tail for diagnostics."""

    chunks: list[str] = []
    total = 0
    try:
        while True:
            chunk = pipe.read(8192)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            while total > limit and len(chunks) > 1:
                total -= len(chunks.pop(0))
    except (OSError, ValueError):
        pass
    finally:
        try:
            pipe.close()
        except OSError:
            pass
    return "".join(chunks)


def terminate_active_processes() -> None:
    """Best-effort shutdown for ffmpeg children owned by the current app."""

    with _ACTIVE_LOCK:
        active = list(_ACTIVE_PROCS)
    for proc in active:
        _terminate_owned(proc)
    with _ACTIVE_LOCK:
        _ACTIVE_PROCS.clear()


def active_process_count() -> int:
    with _ACTIVE_LOCK:
        return len(_ACTIVE_PROCS)


def last_proxy_backend() -> str:
    """The backend that produced the most recent analysis proxy."""

    return _LAST_PROXY_BACKEND


def _run(
    cmd: Sequence[str],
    timeout: float | None = None,
    *,
    cwd: str | Path | None = None,
    cancel: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one child process, optionally polling a user cancel callback.

    Cancellation is checked between bounded polling slices. A cancelled run
    raises ``Cancelled``; it is never reported as a codec/timeout failure.
    The cancel path drains stdout/stderr on reader threads and keeps only the
    tail, so a chatty child can neither fill a pipe (deadlock) nor grow memory
    without bound.
    """

    args = [str(part) for part in cmd]
    try:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_NO_WINDOW,
            cwd=str(cwd) if cwd is not None else None,
        )
    except FileNotFoundError as exc:
        raise FFmpegNotFound(f"Could not execute {cmd[0]!r}") from exc
    with _ACTIVE_LOCK:
        _ACTIVE_PROCS.add(proc)
    started = time.monotonic()
    try:
        if cancel is None:
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                _terminate_owned(proc)
                _collect(proc)
                raise FFmpegError(f"Command timed out after {timeout}s: {cmd[0]}")
            return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)

        captured = {"out": "", "err": ""}
        readers: list[threading.Thread] = []
        for pipe, key in ((proc.stdout, "out"), (proc.stderr, "err")):
            if pipe is None:
                continue
            reader = threading.Thread(
                target=lambda p=pipe, k=key: captured.__setitem__(k, _drain_bounded(p)),
                daemon=True,
            )
            reader.start()
            readers.append(reader)
        try:
            while True:
                if proc.poll() is not None:
                    break
                if timeout is not None:
                    remaining = timeout - (time.monotonic() - started)
                    if remaining <= 0:
                        _terminate_owned(proc)
                        raise FFmpegError(
                            f"Command timed out after {timeout}s: {cmd[0]}"
                        )
                if cancel():
                    _terminate_owned(proc)
                    raise Cancelled(f"Cancelled {Path(args[0]).name}")
                time.sleep(
                    _CANCEL_POLL_SECONDS
                    if timeout is None
                    else min(_CANCEL_POLL_SECONDS, max(0.01, remaining))
                )
        finally:
            for reader in readers:
                reader.join(timeout=2.0)
        return subprocess.CompletedProcess(
            args,
            proc.returncode if proc.returncode is not None else -1,
            captured["out"],
            captured["err"],
        )
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE_PROCS.discard(proc)


def _tail(text: str, lines: int = 6) -> str:
    cleaned = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return " | ".join(cleaned[-lines:])


def _checked(
    cmd: Sequence[str], timeout: float | None = None, *, cancel: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess[str]:
    proc = _run(cmd, timeout=timeout, cancel=cancel)
    if proc.returncode != 0:
        raise FFmpegError(_tail(proc.stderr or proc.stdout) or f"Command failed: {cmd[0]}")
    return proc


def publish_unique(
    temp: Path | str,
    final: Path | str,
    *,
    limit: int = 1000,
) -> Path:
    """Publish ``temp`` at the first free ``final``/``_2``/``_3``... name.

    The destination is claimed with :func:`atomic_publish`, so a concurrent
    job that chose the same name loses the race and lands on the next suffix
    instead of overwriting the winner. ``limit`` matches the historical
    filename search bound.
    """

    base = output_entry(final)
    last_error: OSError | None = None
    for index in range(1, max(2, int(limit))):
        candidate = (
            base
            if index == 1
            else base.with_name(f"{base.stem}_{index}{base.suffix}")
        )
        try:
            return atomic_publish(temp, candidate)
        except FileExistsError as exc:
            last_error = exc
            continue
    raise ClipperError(
        f"Could not find a free filename for {base.name}"
    ) from last_error


def _bins(binaries: FFmpegBinaries | None) -> FFmpegBinaries:
    return binaries or find_ffmpeg()


def private_output_path(final: Path | str) -> Path:
    """Return an unused, same-directory temp path that keeps ``final``'s suffix.

    Rendering into this path lets a job fail or be cancelled without touching
    any other job's output. Callers publish it with :func:`atomic_publish`.
    """

    out = output_entry(final)
    out.parent.mkdir(parents=True, exist_ok=True)
    return _temp_sibling(out)


def _exclusive_copy(temp: Path, final: Path) -> None:
    """No-clobber publish for filesystems without hard links.

    ``O_EXCL`` atomically reserves the destination, so a concurrent publisher
    gets ``FileExistsError`` and picks the next ``_2`` name. The byte copy is
    not atomic; a reader can observe a growing file until it is complete.
    """

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(final, flags)
    try:
        with os.fdopen(fd, "wb") as dst, open(temp, "rb") as src:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
    except BaseException:
        _discard(final)
        raise


def atomic_publish(temp: Path | str, final: Path | str) -> Path:
    """Publish ``temp`` at ``final`` atomically, never replacing a file.

    Raises ``FileExistsError`` when another job already owns ``final`` so the
    caller can retry with the next ``_2`` collision name.

    * Windows: ``os.rename`` does not replace an existing destination.
    * POSIX: ``os.link`` is an atomic no-clobber publish. Filesystems that do
      not support hard links fall back to an exclusive create + copy, which is
      still no-clobber but not atomic.

    The destination parent is canonicalized and the basename is kept as a new
    entry (see :func:`output_entry`), so a dangling link or junction at the
    final name can never redirect the publish outside the validated folder.
    """

    src = Path(temp)
    dst = output_entry(final)
    dst.parent.mkdir(parents=True, exist_ok=True)
    # Check the name first: Windows refuses some occupied destinations (a
    # dangling junction, a directory) with PermissionError/bare OSError rather
    # than the documented FileExistsError, and callers must see one collision
    # signal so they can move to the next ``_2`` name. The claim below is still
    # the real no-clobber decision.
    if entry_exists(dst):
        raise FileExistsError(str(dst))
    if os.name == "nt":
        os.rename(src, dst)
        return dst

    try:
        os.link(src, dst)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _HARDLINK_UNSUPPORTED:
            raise
        _exclusive_copy(src, dst)
    _discard(src)
    return dst


def nvidia_memory_mb() -> int | None:
    """Total VRAM of the selected NVIDIA GPU, or None when unavailable."""

    from .gpu import query_nvidia_memory

    snapshot = query_nvidia_memory()
    return snapshot.total_mb if snapshot is not None else None


def ffmpeg_version(binaries: FFmpegBinaries | None = None) -> str:
    bins = _bins(binaries)
    proc = _run([bins.ffmpeg, "-version"])
    if proc.returncode != 0:
        return "unknown"
    return (proc.stdout or "").splitlines()[0].strip()


@lru_cache(maxsize=32)
def has_encoder(name: str, binaries: FFmpegBinaries | None = None) -> bool:
    bins = _bins(binaries)
    proc = _run([bins.ffmpeg, "-hide_banner", "-encoders"])
    return name in (proc.stdout or "")


@lru_cache(maxsize=8)
def _nvenc_probe(ffmpeg_path: str) -> bool:
    """Actually try a one-frame NVENC encode; listed != usable."""

    proc = _run(
        [
            ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=256x144:d=0.2",
            "-frames:v",
            "1",
            "-c:v",
            "h264_nvenc",
            "-f",
            "null",
            "-",
        ],
        timeout=30,
    )
    return proc.returncode == 0


def nvenc_available(binaries: FFmpegBinaries | None = None) -> bool:
    """Return True only when the H.264 NVENC encoder can actually encode."""

    bins = _bins(binaries)
    if not has_encoder("h264_nvenc", bins):
        return False
    return _nvenc_probe(str(bins.ffmpeg))


def resolve_encoder(encoder: str, binaries: FFmpegBinaries | None = None) -> str:
    """Resolve 'auto' to NVENC when it actually works, otherwise libx264."""

    if encoder in {"auto", "gpu"}:
        return "h264_nvenc" if nvenc_available(binaries) else "libx264"
    return encoder


def _thread_args(threads: int) -> list[str]:
    if threads <= 0:
        return []
    return ["-threads", str(max(1, int(threads)))]


def _filter_thread_args(threads: int) -> list[str]:
    if threads <= 0:
        return []
    return ["-filter_threads", str(max(1, int(threads)))]


def _parse_fps(value: str | None) -> float:
    if not value or value in {"0/0", "N/A"}:
        return 0.0
    if "/" in value:
        num, den = value.split("/", 1)
        try:
            return float(num) / float(den) if float(den) else 0.0
        except ValueError:
            return 0.0
    try:
        return float(value)
    except ValueError:
        return 0.0


def probe_media(
    path: Path | str,
    binaries: FFmpegBinaries | None = None,
    *,
    cancel: Callable[[], bool] | None = None,
) -> MediaInfo:
    bins = _bins(binaries)
    target = Path(path)
    proc = _checked(
        [
            bins.ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(target),
        ],
        timeout=120, cancel=cancel,
    )
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise FFmpegError(f"ffprobe returned invalid JSON for {target.name}") from exc

    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    video = next(
        (
            s for s in streams
            if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")
        ),
        None,
    )
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise FFmpegError(f"No video stream found in {target.name}")

    duration = 0.0
    for candidate in (fmt.get("duration"), video.get("duration")):
        try:
            value = float(candidate)
            if math.isfinite(value) and value > 0:
                duration = value
                break
        except (TypeError, ValueError):
            continue

    try:
        video_start = float(video.get("start_time")) - float(fmt.get("start_time"))
    except (TypeError, ValueError):
        video_start = 0.0
    if not 0 <= video_start <= duration:
        video_start = 0.0

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    # Modern MP4 files carry a display matrix. Older files can have a rotate
    # tag instead. FFmpeg applies the rotation before our scaling filters.
    rotations = [side.get("rotation") for side in video.get("side_data_list") or []]
    rotations.append((video.get("tags") or {}).get("rotate"))
    for value in rotations:
        try:
            rotation = round(float(value))
        except (TypeError, ValueError, OverflowError):
            continue
        if rotation % 180 == 90:
            width, height = height, width
        break

    try:
        size_bytes = int(fmt.get("size") or target.stat().st_size)
    except (TypeError, ValueError, OSError):
        size_bytes = 0

    return MediaInfo(
        path=str(target.resolve()),
        duration=max(0.0, duration),
        width=width,
        height=height,
        fps=_parse_fps(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        has_audio=audio is not None,
        video_codec=str(video.get("codec_name") or ""),
        audio_codec=str((audio or {}).get("codec_name") or ""),
        size_bytes=size_bytes,
        video_start=video_start,
    )


def extract_audio(
    path: Path | str,
    output_wav: Path | str,
    bins: FFmpegBinaries | None = None,
    threads: int = 0,
    *,
    duration: float = 0.0,
) -> Path:
    """Extract the first track on the source clock for analysis and speech."""

    bins = _bins(bins)
    out = Path(output_wav)
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = private_output_path(out)
    try:
        _checked(
            [
                bins.ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                *_thread_args(threads),
                "-i",
                str(path),
                *(["-t", f"{duration:.6f}"] if duration > 0 else []),
                "-map",
                "0:a:0",
                "-vn",
                "-af",
                _AUDIO_SYNC,
                "-map_metadata",
                "-1",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                *_thread_args(threads),
                str(staging),
            ],
            timeout=900,
        )
        if not staging.is_file() or staging.stat().st_size <= 44:
            raise FFmpegError("ffmpeg produced an empty audio track")
        os.replace(staging, out)
    finally:
        _discard(staging)
    return out


def make_proxy(
    path: Path | str,
    output_mp4: Path | str,
    fps: float = 4.0,
    width: int = 320,
    bins: FFmpegBinaries | None = None,
    threads: int = 0,
    gpu: bool = False,
    video_start: float = 0.0,
) -> Path:
    """Create a tiny low-fps proxy so OpenCV can scan long footage quickly.

    With ``gpu=True`` this tries a hardware decode + NVENC proxy, then falls
    back to NVENC without hardware decode, then CPU libx264, then mjpeg.
    """

    bins = _bins(bins)
    out = Path(output_mp4)
    out.parent.mkdir(parents=True, exist_ok=True)
    nvenc = gpu and nvenc_available(bins)
    intro = (
        f"setpts=PTS-STARTPTS,tpad=start_duration={video_start:.6f}:color=black,"
        if video_start > 0 else ""
    )

    def command(use_hwaccel: bool, use_nvenc: bool, codec: str, target: Path) -> list[str]:
        cmd = [bins.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
        if use_hwaccel:
            cmd.extend(["-hwaccel", "auto"])
        cmd.extend(_thread_args(threads))
        cmd.extend(_filter_thread_args(threads))
        cmd.extend([
            "-i", str(path), "-map", "0:V:0", "-an",
            "-vf", f"{intro}fps={fps}:start_time=0,{_fit_picture(width)}",
        ])
        if use_nvenc:
            cmd.extend(["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "30"])
        elif codec == "libx264":
            cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-crf", "30"])
        else:
            cmd.extend(["-c:v", "mjpeg", "-q:v", "6"])
        cmd.extend(["-pix_fmt", "yuv420p", *_thread_args(threads), str(target)])
        return cmd

    attempts: list[tuple[str, bool, bool, str]] = []
    if nvenc:
        attempts.append(("NVENC + hardware decode", True, True, "h264_nvenc"))
        attempts.append(("NVENC", False, True, "h264_nvenc"))
    attempts.append(("libx264 (CPU)", False, False, "libx264"))
    attempts.append(("mjpeg (CPU)", False, False, "mjpeg"))

    global _LAST_PROXY_BACKEND
    last_error = ""
    for label, use_hwaccel, use_nvenc, codec in attempts:
        staging = private_output_path(out)
        try:
            proc = _run(
                command(use_hwaccel, use_nvenc, codec, staging),
                timeout=3600,
            )
            if (
                proc.returncode == 0
                and staging.is_file()
                and staging.stat().st_size > 0
            ):
                os.replace(staging, out)
                _LAST_PROXY_BACKEND = label
                return out
            last_error = _tail(proc.stderr or proc.stdout)
        finally:
            _discard(staging)
    _LAST_PROXY_BACKEND = "failed"
    raise FFmpegError(last_error or "Could not build the analysis proxy")


def make_thumbnail(
    path: Path | str,
    timestamp: float,
    output_jpg: Path | str,
    width: int = 480,
    bins: FFmpegBinaries | None = None,
    crop: tuple[float, float, float, float] | None = None,
) -> Path:
    bins = _bins(bins)
    out = Path(output_jpg)
    out.parent.mkdir(parents=True, exist_ok=True)
    video_filter = _fit_picture(width)
    if crop is not None:
        x, y, w, h = crop
        video_filter = f"crop=iw*{w:.4f}:ih*{h:.4f}:iw*{x:.4f}:ih*{y:.4f},{video_filter}"
    staging = private_output_path(out)
    try:
        _checked(
            [
                bins.ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-threads",
                "1",
                "-ss",
                f"{max(0.0, timestamp):.3f}",
                "-i",
                str(path),
                "-map",
                "0:V:0",
                "-frames:v",
                "1",
                "-vf",
                video_filter,
                "-q:v",
                "3",
                str(staging),
            ],
            timeout=120,
        )
        if not staging.is_file() or staging.stat().st_size == 0:
            raise FFmpegError("ffmpeg produced an empty thumbnail")
        # Direct preview callers intentionally overwrite their target. Rendering
        # to a temp file first means a failure/cancel never leaves a truncated
        # JPEG and two concurrent writers never interleave bytes.
        os.replace(staging, out)
    finally:
        _discard(staging)
    return out


def _video_encode_args(
    encoder: str,
    crf: int,
    preset: str,
    *,
    pixel_format: str = "yuv420p",
) -> list[str]:
    if encoder in {"h264_nvenc", "hevc_nvenc"}:
        args = [
            "-c:v",
            encoder,
            "-preset",
            "p4",
            "-cq",
            str(crf),
            "-b:v",
            "0",
            "-pix_fmt",
            pixel_format,
        ]
        if encoder == "hevc_nvenc":
            args.extend(["-tag:v", "hvc1"])
        return args
    if encoder == "libx265":
        return [
            "-c:v",
            "libx265",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            pixel_format,
            "-tag:v",
            "hvc1",
        ]
    return [
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-pix_fmt",
        pixel_format,
    ]


def _even(value: int) -> int:
    return max(2, int(value) // 2 * 2)


def _fit_picture(width: int, height: int = 4096) -> str:
    """Square pixels for OpenCV, JPEG and exports, bounded even for extreme SAR."""
    width, height = _even(width), _even(height)
    return (
        f"scale=w='max(2,2*round(min({width},{height}*dar)/2))':"
        f"h='max(2,2*round(min({height},{width}/dar)/2))',setsar=1"
    )


def _scale_filter(
    width: int,
    height: int,
    fit: str,
) -> str:
    width = _even(width)
    height = _even(height)
    if fit == "pad":
        return (
            f"{_fit_picture(width, height)},"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
    if fit == "stretch":
        return f"scale={width}:{height},setsar=1"
    if fit == "crop":
        return (
            f"crop=w='max(2,trunc(min(iw,ih*{width}/{height}/sar)/2)*2)':"
            f"h='max(2,trunc(min(ih,iw*{height}/{width}*sar)/2)*2)',"
            f"scale={width}:{height},setsar=1"
        )
    return _fit_picture(width, height)


def _reframe_filter(plan: Any, target_width: int, target_height: int) -> str:
    if target_width < 2 or target_height < 2:
        raise FFmpegError("The reframe target size is invalid")
    crop_width = _even(int(getattr(plan, "crop_width", 0) or 0))
    crop_height = _even(int(getattr(plan, "crop_height", 0) or 0))
    if crop_width < 2 or crop_height < 2:
        raise FFmpegError("The reframe plan has an invalid crop size")
    static_x = max(0, int(getattr(plan, "static_x", 0) or 0))
    static_y = max(0, int(getattr(plan, "static_y", 0) or 0))
    filters = [
        f"crop@reframe={crop_width}:{crop_height}:{static_x}:{static_y}",
        _scale_filter(target_width, target_height, "stretch"),
    ]
    return ",".join(filters)


def _check_recording_size(path: Path, info: MediaInfo) -> None:
    if info.size_bytes and path.stat().st_size != info.size_bytes:
        raise FFmpegError(f"{path.name} changed since the scan. Scan the recording again.")


def export_media(
    path: Path | str,
    bins: FFmpegBinaries,
    source_info: MediaInfo | None,
    *,
    cancel: Callable[[], bool] | None = None,
) -> MediaInfo:
    """Check the original before using saved timing or probing an older review."""

    if source_info is not None:
        _check_recording_size(Path(path), source_info)
        if source_info.video_start is not None:
            return source_info
    return probe_media(path, bins, cancel=cancel)


def render_clip(
    input_path: Path | str,
    clip: ClipWindow,
    output_path: Path | str,
    reencode: bool = False,
    encoder: str = "libx264",
    crf: int = 20,
    preset: str = "veryfast",
    bins: FFmpegBinaries | None = None,
    threads: int = 0,
    *,
    target_width: int = 0,
    target_height: int = 0,
    fit: str = "source",
    fps: int = 0,
    audio_bitrate: str = "192k",
    reframe_plan: Any | None = None,
    fallback_encoder: str = "libx264",
    cancel: Callable[[], bool] | None = None,
    source_info: MediaInfo | None = None,
) -> tuple[Path, bool]:
    """Render one clip. Returns (published_path, used_reencode).

    Stream copy can include footage from an earlier keyframe. Re-encoding
    provides precise cuts. The video and first audio track are checked before
    publication. Failed tracking can retry with a static crop, and failed
    stream copy or hardware encoding can retry with the software encoder.

    Every attempt writes to a private same-directory temp file. The successful
    file is published atomically without replacing an existing output, so two
    concurrent exports of the same name keep both files (``_2``, ``_3``, ...).
    ``cancel`` is polled while FFmpeg runs; a cancelled render raises
    ``Cancelled`` and leaves no partial file.
    """

    bins = _bins(bins)
    src = Path(input_path).expanduser().resolve()
    source_info = export_media(src, bins, source_info, cancel=cancel)
    video_start = source_info.video_start or 0.0
    if not 0 <= video_start <= source_info.duration:
        raise FFmpegError("Invalid video start time. Scan the recording again.")
    if clip.end <= video_start:
        raise FFmpegError(
            f"This cut ends before the first video frame at {video_start:.2f} s. Extend the range."
        )
    # Even -ss 0 can skip sound before the first picture. In that interval,
    # read from the beginning and shift both streams to the same cut clock.
    intro = max(0.0, video_start - clip.start)
    seek = []
    if clip.start > 0:
        seek = (
            ["-itsoffset", f"{-clip.start:.6f}"] if intro
            else ["-ss", f"{clip.start:.6f}"]
        )
    # Only the folder is re-resolved; the basename stays a name to claim. A
    # dangling link at the final name must not redirect the render elsewhere.
    out = output_entry(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    duration = max(0.05, clip.end - clip.start)
    resolved_encoder = resolve_encoder(encoder, bins)
    wants_filter = bool(
        (target_width and target_height)
        or fps
        or (reframe_plan is not None)
    )
    force_encode = bool(reencode or wants_filter)

    def filters(use_reframe: bool) -> str:
        parts: list[str] = []
        if intro:
            parts.append(f"setpts=PTS-STARTPTS,tpad=start_duration={intro:.6f}:color=black")
        if use_reframe and reframe_plan is not None:
            parts.append("sendcmd=f=reframe.cmd")
            parts.append(_reframe_filter(reframe_plan, target_width, target_height))
        elif target_width and target_height:
            parts.append(_scale_filter(target_width, target_height, fit))
        if fps:
            parts.append(f"fps={max(1, int(fps))}")
        return ",".join(part for part in parts if part)

    def build(
        force_reencode: bool,
        video_encoder: str = resolved_encoder,
        *,
        target: Path,
        use_reframe: bool = True,
        use_crop: bool = True,
    ) -> list[str]:
        cmd = [
            bins.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            *_thread_args(threads),
            *seek,
            "-i",
            str(src),
            "-t",
            f"{duration:.3f}",
            "-map",
            "0:V:0",
            "-map",
            "0:a:0?",
            "-map_metadata",
            "-1",
            "-map_metadata:s",
            "-1",
            "-map_chapters",
            "-1",
        ]
        if force_reencode:
            cmd.extend(_video_encode_args(video_encoder, crf, preset))
            # In the pinned FFmpeg 9.1 build NMR stalled on delayed 44.1 kHz
            # mono and twoloop on a tone before the first picture.
            cmd.extend([
                "-af", _AUDIO_SYNC, "-c:a", "aac", "-aac_coder", "fast",
                "-b:a", str(audio_bitrate),
            ])
            cmd.extend(_thread_args(threads))
            active_filter = filters(use_reframe) if use_crop else ""
            if active_filter:
                cmd.extend(["-vf", active_filter])
        else:
            cmd.extend(["-c", "copy"])
            if intro and clip.start > 0:
                # Keep the first keyframe's decode packets but drop audio
                # from before the requested start.
                cmd.extend(["-copypriorss:v", "1", "-copypriorss:a", "0"])
        if target.suffix.lower() in {".mp4", ".mov", ".m4v"}:
            cmd.extend(["-movflags", "+faststart"])
        cmd.append(str(target))
        return cmd

    run_extra: dict[str, Any] = {} if cancel is None else {"cancel": cancel}

    def run_attempt(
        force_reencode: bool,
        video_encoder: str = resolved_encoder,
        *,
        use_reframe: bool = True,
        use_crop: bool = True,
    ) -> tuple[subprocess.CompletedProcess[str], bool, Path]:
        """Render one attempt into a private temp file next to the destination."""

        nonlocal used_reencode
        staging = private_output_path(out)
        try:
            if use_reframe and reframe_plan is not None:
                with tempfile.TemporaryDirectory(prefix="clipper_reframe_") as raw:
                    temp = Path(raw)
                    command_writer = getattr(reframe_plan, "command_text", None)
                    try:
                        command_text = (
                            command_writer(fps=60.0) if callable(command_writer) else ""
                        )
                    except TypeError:
                        command_text = (
                            command_writer() if callable(command_writer) else ""
                        )
                    (temp / "reframe.cmd").write_text(
                        str(command_text),
                        encoding="utf-8",
                    )
                    cmd = build(
                        force_reencode,
                        video_encoder,
                        target=staging,
                        use_reframe=True,
                        use_crop=use_crop,
                    )
                    # The filter uses a relative filename so Windows drive
                    # letters never need filter escaping.
                    proc = _run(cmd, timeout=3600, cwd=temp, **run_extra)
            else:
                proc = _run(
                    build(
                        force_reencode,
                        video_encoder,
                        target=staging,
                        use_reframe=False,
                        use_crop=use_crop,
                    ),
                    timeout=3600,
                    **run_extra,
                )
        except BaseException:
            _discard(staging)
            raise
        used_reencode = force_reencode
        failed = (
            proc.returncode != 0
            or not staging.is_file()
            or staging.stat().st_size == 0
        )
        return proc, failed, staging

    used_reencode = force_encode
    proc: subprocess.CompletedProcess[str] | None = None
    staging: Path | None = None
    failed = True

    if not force_encode:
        proc, failed, staging = run_attempt(
            False, resolved_encoder, use_reframe=False, use_crop=False
        )
    elif reframe_plan is not None and target_width and target_height:
        # The first render may be a dynamic reframe, a static target size, or a
        # plain frame-accurate encode. Try the richest path first.
        proc, failed, staging = run_attempt(
            True, resolved_encoder, use_reframe=True
        )
        if failed:
            _discard(staging)
            proc, failed, staging = run_attempt(
                True, resolved_encoder, use_reframe=False
            )
    else:
        proc, failed, staging = run_attempt(
            True, resolved_encoder, use_reframe=False
        )

    if failed and (not force_encode or resolved_encoder in {"h264_nvenc", "hevc_nvenc"}):
        # Container/codec mismatch, or a GPU encoder that is listed but unusable
        # on this machine: retry with a clean software output.
        _discard(staging)
        proc, failed, staging = run_attempt(
            True, fallback_encoder, use_reframe=False
        )

    if failed or staging is None:
        if staging is not None:
            _discard(staging)
        raise FFmpegError(
            _tail((proc.stderr or proc.stdout) if proc is not None else "")
            or f"Failed to render {out.name}"
        )

    try:
        verified = probe_media(staging, bins, cancel=cancel)
        if verified.has_audio != source_info.has_audio:
            raise FFmpegError(
                "The exported audio does not match the recording. Check whether the first "
                "audio track covers this range, or try a precise cut."
            )
        if verified.duration <= 0 or (used_reencode and abs(verified.duration - duration) > 0.6):
            raise FFmpegError("The exported duration is incorrect. Check the recording and range.")
        if cancel is not None and cancel():
            raise Cancelled("Export cancelled")
        _check_recording_size(src, source_info)
        published = publish_unique(staging, out)
    finally:
        _discard(staging)
    return published, used_reencode
