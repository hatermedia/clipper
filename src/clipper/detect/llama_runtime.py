"""On-demand llama.cpp runtime and local model downloads.

Clipper used to depend on a separately installed Ollama daemon. This module
keeps the same local-only guarantees with a much smaller footprint: a pinned
llama.cpp server, GGUF model files, and no system-wide install.

The runtime is optional and downloaded on demand. Models are stored under
%LOCALAPPDATA%\\Clipper so they survive app upgrades and are shared by every
install of the same user.
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ..gpu import (
    VramError,
    check_vram,
    is_oom_text,
    wait_for_vram_recovery,
)

RUNTIME_VERSION = "b12776"
RUNTIME_DIR_NAME = f"llama-{RUNTIME_VERSION}"
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
ProgressFn = Callable[[int, int], None]
CancelledFn = Callable[[], bool]

# The llama.cpp release is built with the MSVC toolchain but does not include
# the Visual C++ runtime. Clipper carries these DLLs for its own process, so
# copy them beside llama-server.exe instead of requiring a system-wide
# VC++ Redistributable install.
RUNTIME_DLLS = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "concrt140.dll",
)


@dataclass(frozen=True)
class RuntimeFile:
    name: str
    url: str
    sha256: str
    size: int


@dataclass(frozen=True)
class ModelFile:
    role: str
    filename: str
    url: str
    sha256: str
    size: int


@dataclass(frozen=True)
class ModelSpec:
    id: str
    name: str
    tier: str
    description: str
    params: str
    vram_gb: float
    # Measured incremental allocation on an RTX 3080 at the default context,
    # including the CUDA context. vram_gb remains the conservative total budget
    # shown in the UI and docs.
    runtime_vram_mb: int = 0
    files: tuple[ModelFile, ...] = ()
    context: int = 8192
    server_args: tuple[str, ...] = ()
    vision: bool = True
    audio: bool = True
    engine: str = "llamacpp"
    license: str = ""
    license_url: str = ""
    experimental: bool = False


RUNTIME_FILES = (
    RuntimeFile(
        name="llama-cuda.zip",
        url=(
            "https://github.com/ggml-org/llama.cpp/releases/download/"
            f"{RUNTIME_VERSION}/llama-{RUNTIME_VERSION}-bin-win-cuda-12.4-x64.zip"
        ),
        sha256="661637CFC6D75F63FD8BC9E837C70A2221A62EB1C91DEA91088681AB878C238E",
        size=357_982_680,
    ),
    RuntimeFile(
        name="cudart.zip",
        url=(
            "https://github.com/ggml-org/llama.cpp/releases/download/"
            f"{RUNTIME_VERSION}/cudart-llama-bin-win-cuda-12.4-x64.zip"
        ),
        sha256="8C79A9B226DE4B3CACFD1F83D24F962D0773BE79F1E7B75C6AF4DED7E32AE1D6",
        size=391_443_627,
    ),
)

LFM3_OMNI_2B = ModelSpec(
    id="lfm3-omni-2b",
    name="LFM3-Omni-2B",
    tier="Lite",
    description=(
        "Fastest option. Watches the HUD and hears laughter and tone, but is "
        "less accurate on complex scenes. Use Standard for better clips."
    ),
    params="2B",
    vram_gb=4.0,
    runtime_vram_mb=3000,
    context=8192,
    files=(
        ModelFile(
            role="model",
            filename="model.gguf",
            url=(
                "https://registry.ollama.ai/v2/library/lfm3-omni/blobs/"
                "sha256-9f8d30e9d4fd7a9349d586e077988229b3ca0a0e4ad730897563d1eccc9893e2"
            ),
            sha256="9f8d30e9d4fd7a9349d586e077988229b3ca0a0e4ad730897563d1eccc9893e2",
            size=1_099_630_080,
        ),
        ModelFile(
            role="mmproj",
            filename="mmproj.gguf",
            url=(
                "https://registry.ollama.ai/v2/library/lfm3-omni/blobs/"
                "sha256-92907148363ed89f67c46a09264bf2635d4069a66ced26db75abd63370eddb7e"
            ),
            sha256="92907148363ed89f67c46a09264bf2635d4069a66ced26db75abd63370eddb7e",
            size=949_841_248,
        ),
    ),
    license="LFM Open License v1.0",
    license_url=(
        "https://huggingface.co/LiquidAI/LFM3-Omni-2B/blob/"
        "481be81f08f3a8f6bec402b3f413a8f07fa9f660/LICENSE"
    ),
)

MINICPM_O_4_5 = ModelSpec(
    id="minicpm-o-4.5",
    name="MiniCPM-o 4.5",
    tier="Standard",
    description=(
        "9B vision model with stronger scene and HUD understanding. Pairs with "
        "LFM3-Omni for audio; best on a 10-12 GB GPU."
    ),
    params="9B",
    vram_gb=8.5,
    runtime_vram_mb=6600,
    context=4096,
    audio=False,
    files=(
        ModelFile(
            role="model",
            filename="model.gguf",
            url=(
                "https://huggingface.co/openbmb/MiniCPM-o-4_5-gguf/resolve/main/"
                "MiniCPM-o-4_5-Q4_K_M.gguf"
            ),
            sha256="1237A97EE081B8ABEBC47AA7DAD565701E8F5F904CDC92F6723AC4281BBC0932",
            size=5_026_714_400,
        ),
        ModelFile(
            role="vision",
            filename="vision.gguf",
            url=(
                "https://huggingface.co/openbmb/MiniCPM-o-4_5-gguf/resolve/main/"
                "vision/MiniCPM-o-4_5-vision-F16.gguf"
            ),
            sha256="1453678CC4E4FE18DE241952962E234F265CB8DDA780773526103AB8BA82F421",
            size=1_095_113_184,
        ),
    ),
    engine="llamacpp",
    license="Apache-2.0",
    license_url="https://huggingface.co/openbmb/MiniCPM-o-4_5-gguf",
    experimental=True,
)

GEMMA_4_12B = ModelSpec(
    id="gemma4-12b",
    name="Gemma 4 12B",
    tier="Google",
    description=(
        "Google 12B vision model with strong reasoning and HUD reading. Pairs "
        "with LFM3-Omni for audio; best on a 12 GB GPU."
    ),
    params="12B",
    vram_gb=10.5,
    runtime_vram_mb=8100,
    context=4096,
    audio=False,
    files=(
        ModelFile(
            role="model",
            filename="model.gguf",
            url=(
                "https://registry.ollama.ai/v2/library/gemma4/blobs/"
                "sha256-bb722270d54346adc198f213851dbe0207e87c3ecf2a0aff4d92262726215391"
            ),
            sha256="bb722270d54346adc198f213851dbe0207e87c3ecf2a0aff4d92262726215391",
            size=7_381_383_680,
        ),
        ModelFile(
            role="mmproj",
            filename="mmproj.gguf",
            url=(
                "https://registry.ollama.ai/v2/library/gemma4/blobs/"
                "sha256-0cb0cd0a5c499d92942caa22fe5abb98f6e8874868d590e2b094ece4ac8e6d28"
            ),
            sha256="0cb0cd0a5c499d92942caa22fe5abb98f6e8874868d590e2b094ece4ac8e6d28",
            size=175_115_616,
        ),
    ),
    engine="llamacpp",
    license="Apache-2.0",
    license_url="https://ai.google.dev/gemma/docs/gemma_4_license",
    experimental=True,
)

MODELS: tuple[ModelSpec, ...] = (
    LFM3_OMNI_2B,
    MINICPM_O_4_5,
    GEMMA_4_12B,
)
MODEL_BY_ID = {spec.id: spec for spec in MODELS}
MODEL_ALIASES = {
    "lfm3-omni": "lfm3-omni-2b",
    "lfm3-omni:latest": "lfm3-omni-2b",
    "minicpm-o-4_5": "minicpm-o-4.5",
    "gemma4:12b": "gemma4-12b",
}


def model_spec(model_id: str) -> ModelSpec | None:
    key = model_id.strip().lower()
    return MODEL_BY_ID.get(MODEL_ALIASES.get(key, key))


def expected_runtime_mb(spec: ModelSpec) -> int:
    """Expected additional GPU allocation for a model, in MiB."""
    return spec.runtime_vram_mb or int(spec.vram_gb * 1024)


def runtime_root() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    return base / "Clipper" / "ai-runtime" / RUNTIME_DIR_NAME


def runtime_server() -> Path:
    return runtime_root() / "llama-server.exe"


def runtime_ready() -> bool:
    server = runtime_server()
    return server.is_file() and (runtime_root() / ".ready").is_file()


def model_root() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    return base / "Clipper" / "ai-models"


def model_dir(spec: ModelSpec) -> Path:
    return model_root() / spec.id


def model_paths(spec: ModelSpec) -> dict[str, Path]:
    return {
        item.role: model_dir(spec) / item.filename for item in spec.files
    }


def model_ready(spec: ModelSpec) -> bool:
    if spec.engine == "external" or not spec.files:
        return False
    marker = model_dir(spec) / ".ready"
    if not marker.is_file():
        return False
    for item in spec.files:
        path = model_dir(spec) / item.filename
        if not path.is_file() or path.stat().st_size != item.size:
            return False
    return True


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _runtime_dll_sources() -> list[Path]:
    sources: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        sources.append(Path(meipass))
    try:
        import PySide6

        sources.append(Path(PySide6.__file__).resolve().parent)
    except Exception:
        pass
    system_root = os.environ.get("SystemRoot")
    if system_root:
        sources.append(Path(system_root) / "System32")
    return sources


def _stage_runtime_dlls(root: Path) -> None:
    """Copy the MSVC runtime beside llama-server.exe.

    llama-server runs from %LOCALAPPDATA%, so it cannot see the app's
    _internal directory. Staging the runtime makes the on-demand install
    self-contained even when the VC++ Redistributable is not installed.
    """
    sources = _runtime_dll_sources()
    for name in RUNTIME_DLLS:
        target = root / name
        for source in sources:
            candidate = source / name
            if not candidate.is_file():
                continue
            try:
                if (
                    target.is_file()
                    and target.stat().st_size == candidate.stat().st_size
                ):
                    break
                shutil.copy2(candidate, target)
            except OSError:
                continue
            break


def _check_cancelled(cancelled: CancelledFn | None) -> None:
    if cancelled and cancelled():
        raise RuntimeError("cancelled")


def _download(
    url: str,
    target: Path,
    *,
    expected_sha256: str = "",
    expected_size: int = 0,
    progress: ProgressFn | None = None,
    cancelled: CancelledFn | None = None,
    timeout: float = 60.0,
) -> Path:
    _check_cancelled(cancelled)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")

    def verified(path: Path) -> bool:
        try:
            if not path.is_file():
                return False
            if expected_size and path.stat().st_size != expected_size:
                return False
            if expected_sha256 and _sha256(path).lower() != expected_sha256.lower():
                return False
        except OSError:
            return False
        return True

    if target.is_file():
        if verified(target):
            return target
        target.unlink(missing_ok=True)

    # A previous run may have finished the transfer and crashed before the
    # final rename. Validate and promote that .part instead of asking the
    # server for bytes=<size>-, which can never make progress. A stale,
    # oversized, or corrupt partial is discarded so the retry starts at zero.
    if partial.is_file():
        try:
            partial_size = partial.stat().st_size
        except OSError:
            partial_size = 0
        if partial_size == 0 or (
            expected_size and partial_size > expected_size
        ):
            partial.unlink(missing_ok=True)
        elif (expected_size or expected_sha256) and verified(partial):
            _check_cancelled(cancelled)
            # Confirm the completed partial still matches, then promote it
            # before any HTTP request so no impossible range is asked for.
            try:
                partial.replace(target)
            except OSError as exc:
                # Keep the verified partial for a later promotion attempt.
                raise RuntimeError(f"Could not finalize download: {exc}") from exc
            return target
        elif expected_size and partial_size == expected_size:
            # Right length, wrong bytes: never resume from a corrupt file.
            partial.unlink(missing_ok=True)

    attempts = 0
    last_error = ""
    while attempts < 3:
        _check_cancelled(cancelled)
        attempts += 1
        start = partial.stat().st_size if partial.is_file() else 0
        headers = {"User-Agent": "Clipper/1.0"}
        if start:
            headers["Range"] = f"bytes={start}-"
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = getattr(response, "status", 200)
                if start and status != 206:
                    # The server ignored the range request; restart the file.
                    start = 0
                    partial.unlink(missing_ok=True)
                total = expected_size or 0
                length = response.headers.get("Content-Length")
                if length and not total:
                    total = int(length) + start
                if progress:
                    progress(start, total)
                with partial.open("ab" if start else "wb") as handle:
                    downloaded = start
                    while True:
                        _check_cancelled(cancelled)
                        block = response.read(1024 * 1024)
                        if not block:
                            break
                        if expected_size and downloaded + len(block) > expected_size:
                            raise RuntimeError(
                                f"Download exceeds the expected {expected_size} bytes"
                            )
                        handle.write(block)
                        downloaded += len(block)
                        if progress:
                            progress(downloaded, total)
        except RuntimeError:
            # Cancellation keeps the partial so a later run can resume.
            raise
        except urllib.error.HTTPError as exc:
            # 416 means the saved prefix cannot be resumed; drop it and retry
            # from zero instead of requesting the same impossible range.
            if exc.code == 416:
                partial.unlink(missing_ok=True)
            last_error = f"HTTP {exc.code}"
            if attempts >= 3:
                raise RuntimeError(f"Download failed: {exc}") from exc
            time.sleep(1.0)
            continue
        except Exception as exc:
            last_error = str(exc)
            if attempts >= 3:
                raise RuntimeError(f"Download failed: {exc}") from exc
            time.sleep(1.0)
            continue

        try:
            size = partial.stat().st_size if partial.is_file() else 0
        except OSError:
            size = 0
        if expected_size and size != expected_size:
            # Too many or no bytes at all: start over. A short transfer is
            # kept and resumed on the next attempt.
            if size > expected_size or size == 0:
                partial.unlink(missing_ok=True)
            last_error = f"Downloaded {size} bytes, expected {expected_size}"
            if attempts >= 3:
                raise RuntimeError(last_error)
            time.sleep(1.0)
            continue
        if expected_sha256 and (
            not partial.is_file()
            or _sha256(partial).lower() != expected_sha256.lower()
        ):
            partial.unlink(missing_ok=True)
            last_error = "Download checksum did not match"
            if attempts >= 3:
                raise RuntimeError(last_error)
            time.sleep(1.0)
            continue
        _check_cancelled(cancelled)
        partial.replace(target)
        return target
    raise RuntimeError(last_error or "Download failed")


def _make_runtime_stage(root: Path) -> Path:
    """Create an owned staging directory on the runtime's own volume.

    Downloads and zip extraction must not live on the system temp volume:
    an ``os.replace`` promotion is only atomic, and on Windows only
    guaranteed to work at all, within one volume. Keeping the stage beside
    the runtime root turns the final move into a rename and leaves the
    existing runtime untouched when an install fails.
    """

    prefix = f".{root.name}-stage-"
    for parent in (root.parent, root):
        try:
            parent.mkdir(parents=True, exist_ok=True)
            return Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
        except OSError:
            continue
    raise RuntimeError(
        "Could not create a staging directory for the llama.cpp runtime"
    )


def _extract_zip(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            if not (destination / member.filename).resolve().is_relative_to(root):
                raise RuntimeError(
                    f"{archive.name} contains an unsafe path: {member.filename}"
                )
        bundle.extractall(destination)


def _promote_staged_file(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(source, destination)
    except OSError as exc:
        raise RuntimeError(f"Could not install {destination}: {exc}") from exc


def _promote_staged_tree(unpacked: Path, root: Path) -> None:
    for entry in unpacked.iterdir():
        if entry.is_dir():
            for child in entry.rglob("*"):
                if child.is_file():
                    _promote_staged_file(child, root / child.relative_to(entry))
        elif entry.is_file():
            _promote_staged_file(entry, root / entry.name)


def _write_ready_marker(root: Path) -> None:
    marker = root / ".ready"
    temporary = root / f".ready.{os.getpid()}.tmp"
    try:
        temporary.write_text("ok", encoding="utf-8")
        os.replace(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)


def install_runtime(
    progress: ProgressFn | None = None,
    cancelled: CancelledFn | None = None,
) -> Path:
    _check_cancelled(cancelled)
    if runtime_ready():
        _stage_runtime_dlls(runtime_root())
        return runtime_server()
    root = runtime_root()
    root.mkdir(parents=True, exist_ok=True)
    stage = _make_runtime_stage(root)
    try:
        unpacked = stage / "unpacked"
        for item in RUNTIME_FILES:
            archive = _download(
                item.url,
                stage / item.name,
                expected_sha256=item.sha256,
                expected_size=item.size,
                progress=progress,
                cancelled=cancelled,
            )
            _check_cancelled(cancelled)
            _extract_zip(archive, unpacked)
        _check_cancelled(cancelled)
        if runtime_ready():
            # Another install finished while this one was downloading. Its
            # runtime is the same pinned, hash-verified build, so keep it
            # instead of rewriting files underneath a live install.
            _stage_runtime_dlls(root)
            return runtime_server()
        # Only drop the ready marker once every archive is staged and
        # verified. A failed download or extraction leaves the previous
        # runtime and its files exactly as they were.
        (root / ".ready").unlink(missing_ok=True)
        _promote_staged_tree(unpacked, root)
    finally:
        # Remove only our own staging directory, never the runtime root.
        shutil.rmtree(stage, ignore_errors=True)
    server = runtime_server()
    if not server.is_file():
        raise RuntimeError("The llama.cpp runtime did not contain llama-server.exe")
    _stage_runtime_dlls(root)
    _write_ready_marker(root)
    return server


def install_model(
    spec: ModelSpec,
    progress: ProgressFn | None = None,
    cancelled: CancelledFn | None = None,
) -> Path:
    _check_cancelled(cancelled)
    if spec.engine == "external" or not spec.files:
        raise RuntimeError(f"{spec.name} is not available for the managed runtime")
    target_dir = model_dir(spec)
    target_dir.mkdir(parents=True, exist_ok=True)
    # Remove a stale marker before touching files so an interrupted upgrade
    # can never be mistaken for a complete model.
    (target_dir / ".ready").unlink(missing_ok=True)
    for item in spec.files:
        _download(
            item.url,
            target_dir / item.filename,
            expected_sha256=item.sha256,
            expected_size=item.size,
            progress=progress,
            cancelled=cancelled,
        )
    _check_cancelled(cancelled)
    (target_dir / ".ready").write_text("ok", encoding="utf-8")
    return target_dir


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _health(url: str, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url + "/health", timeout=2.0) as response:
                if response.status == 200:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


@dataclass
class LlamaServer:
    spec: ModelSpec
    port: int
    process: subprocess.Popen
    log_path: Path
    started: float = field(default_factory=time.monotonic)
    # Random per-launch key. llama-server's /health stays public, but chat
    # completions require it, so other local processes cannot borrow the GPU
    # model that Clipper started.
    api_key: str = ""

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def alive(self) -> bool:
        return self.process.poll() is None

    def stop(self) -> None:
        if self.process.poll() is None:
            try:
                self.process.terminate()
                self.process.wait(timeout=8)
            except Exception:
                try:
                    self.process.kill()
                    self.process.wait(timeout=4)
                except Exception:
                    pass

    def log_tail(self, limit: int = 1200) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[-limit:]


_SERVERS: dict[str, LlamaServer] = {}


def active_server(model_id: str | None = None) -> LlamaServer | None:
    if model_id is not None:
        server = _SERVERS.get(model_id)
        if server is not None and not server.alive():
            _SERVERS.pop(model_id, None)
            return None
        return server
    for key, server in list(_SERVERS.items()):
        if not server.alive():
            _SERVERS.pop(key, None)
    return next(iter(_SERVERS.values()), None)


def stop_server(model_id: str | None = None) -> None:
    if model_id is not None:
        server = _SERVERS.pop(model_id, None)
        if server is not None:
            server.stop()
        return
    for server in list(_SERVERS.values()):
        server.stop()
    _SERVERS.clear()


atexit.register(stop_server)


def start_server(
    spec: ModelSpec,
    *,
    timeout: float = 120.0,
) -> LlamaServer:
    current = active_server(spec.id)
    if current is not None:
        return current
    if spec.engine != "llamacpp":
        raise RuntimeError(
            f"{spec.name} needs its experimental engine, which is not installed yet"
        )
    if not runtime_ready():
        raise RuntimeError("The local llama.cpp runtime is not installed")
    if not model_ready(spec):
        raise RuntimeError(f"{spec.name} is not downloaded")
    server = runtime_server()
    _stage_runtime_dlls(runtime_root())
    paths = model_paths(spec)
    model = paths.get("model")
    if model is None:
        raise RuntimeError(f"{spec.name} has no language model file")
    expected_mb = expected_runtime_mb(spec)
    last_free_mb: int | None = None

    for attempt in range(2):
        # Re-query immediately before every launch. Games, OBS, browsers, and
        # the previous model stage can change free memory between stages.
        memory_check = check_vram(expected_mb, label=spec.name)
        if memory_check.known:
            last_free_mb = memory_check.memory.free_mb
            if not memory_check.fits:
                raise VramError(
                    f"Insufficient free VRAM to safely initialise {spec.name}. "
                    f"{memory_check.message} Close GPU-heavy applications or "
                    "use the Lite model."
                )
        port = _free_port()
        api_key = secrets.token_urlsafe(32)
        log_path = model_dir(spec) / "server.log"
        command = [
            str(server),
            "-m",
            str(model),
            "-c",
            str(spec.context),
            # One slot. The server default is four, which multiplies the KV
            # cache and can push a 9B model into system RAM on a 10 GB card.
            "-np",
            "1",
            "-ngl",
            "99",
            "--jinja",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--api-key",
            api_key,
        ]
        mmproj = paths.get("mmproj") or paths.get("vision")
        if mmproj is not None and mmproj.is_file():
            command.extend(["--mmproj", str(mmproj)])
        command.extend(spec.server_args)
        log = log_path.open("w", encoding="utf-8", errors="replace")
        try:
            process = subprocess.Popen(
                command,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=_NO_WINDOW,
            )
        finally:
            log.close()
        server_state = LlamaServer(
            spec=spec,
            port=port,
            process=process,
            log_path=log_path,
            api_key=api_key,
        )
        if _health(server_state.base_url, timeout=timeout):
            _SERVERS[spec.id] = server_state
            return server_state
        detail = server_state.log_tail()
        server_state.stop()
        out_of_memory = is_oom_text(detail)
        if out_of_memory and attempt == 0:
            wait_for_vram_recovery(last_free_mb)
            continue
        if out_of_memory:
            raise VramError(
                f"{spec.name} ran out of GPU memory during startup. "
                f"The failed process was stopped. {detail[-600:]}"
            )
        raise RuntimeError(
            f"{spec.name} did not start."
            + (f" {detail}" if detail else "")
        )
    raise VramError(f"{spec.name} could not start after releasing GPU memory.")


def openai_chat_base(
    base_url: str,
    model: str,
    prompt: str,
    *,
    images: Iterable[bytes] = (),
    audio: bytes | None = None,
    max_tokens: int = 320,
    timeout: float = 300.0,
    json_mode: bool = True,
    label: str = "Local server",
    api_key: str = "",
) -> str:
    content: list[dict] = []
    for image in images:
        encoded = base64.b64encode(image).decode("ascii")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
            }
        )
    if audio is not None:
        encoded = base64.b64encode(audio).decode("ascii")
        content.append(
            {
                "type": "input_audio",
                "input_audio": {"data": encoded, "format": "wav"},
            }
        )
    content.append({"type": "text", "text": prompt})
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0.0,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if "gemma4" in model.lower():
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        base_url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        body = exc.read(600).decode("utf-8", errors="replace")
        if "response_format" in body and json_mode:
            return openai_chat_base(
                base_url,
                model,
                prompt,
                images=images,
                audio=audio,
                max_tokens=max_tokens,
                timeout=timeout,
                json_mode=False,
                label=label,
                api_key=api_key,
            )
        raise RuntimeError(f"{label} HTTP {exc.code}: {body}") from exc
    except Exception as exc:
        raise RuntimeError(f"{label} request failed: {exc}") from exc
    try:
        message = data["choices"][0]["message"]
        text = str(message.get("content") or "")
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"{label} returned an unexpected response") from exc
    if not text.strip():
        raise RuntimeError("The local model returned an empty response")
    return text


def openai_chat(
    server: LlamaServer,
    prompt: str,
    *,
    images: Iterable[bytes] = (),
    audio: bytes | None = None,
    max_tokens: int = 320,
    timeout: float = 300.0,
    json_mode: bool = True,
) -> str:
    return openai_chat_base(
        server.base_url,
        server.spec.id,
        prompt,
        images=images,
        audio=audio,
        max_tokens=max_tokens,
        timeout=timeout,
        json_mode=json_mode,
        label="llama.cpp",
        api_key=server.api_key,
    )
