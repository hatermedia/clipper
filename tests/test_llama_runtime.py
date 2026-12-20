from __future__ import annotations

import hashlib
import io
import json
import urllib.error
import urllib.request
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from clipper.detect import llama_runtime
from clipper.detect.llama_runtime import (
    LFM3_OMNI_2B,
    LlamaServer,
    ModelFile,
    model_ready,
    model_spec,
    openai_chat,
)


def test_model_aliases_resolve_to_the_registry_id() -> None:
    assert model_spec("lfm3-omni").id == "lfm3-omni-2b"
    assert model_spec("lfm3-omni:latest").id == "lfm3-omni-2b"
    assert model_spec("gemma4:12b").id == "gemma4-12b"
    assert model_spec("minicpm-o-4_5").id == "minicpm-o-4.5"


def test_registry_model_terms_match_the_pinned_weights() -> None:
    gemma = llama_runtime.GEMMA_4_12B
    assert gemma.license == "Apache-2.0"
    assert gemma.license_url == "https://ai.google.dev/gemma/docs/gemma_4_license"
    assert LFM3_OMNI_2B.license == "LFM Open License v1.0"
    assert LFM3_OMNI_2B.license_url.endswith("/LICENSE")
    root = Path(__file__).resolve().parents[1]
    for spec in (gemma, LFM3_OMNI_2B):
        assert spec.license_url in (root / "THIRD_PARTY_NOTICES.txt").read_text("utf-8")
        native = (root / "native" / "src" / "assets.rs").read_text("utf-8")
        assert spec.license_url in native
        for file in spec.files:
            assert file.sha256 in native


def test_model_ready_requires_every_file_and_a_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = replace(
        LFM3_OMNI_2B,
        id="test-model",
        files=(
            ModelFile("model", "model.gguf", "https://example/model", "", 4),
            ModelFile("mmproj", "mmproj.gguf", "https://example/mmproj", "", 5),
        ),
    )
    target = tmp_path / spec.id
    target.mkdir()
    monkeypatch.setattr(llama_runtime, "model_dir", lambda _spec: target)
    (target / "model.gguf").write_bytes(b"1234")
    (target / "mmproj.gguf").write_bytes(b"12345")
    assert model_ready(spec) is False
    (target / ".ready").write_text("ok", encoding="utf-8")
    assert model_ready(spec) is True
    (target / "mmproj.gguf").write_bytes(b"1234")
    assert model_ready(spec) is False


class _FakeProcess:
    def poll(self):
        return None


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, *args):
        return json.dumps(self.payload).encode("utf-8")


def test_openai_chat_sends_images_audio_and_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict = {}

    def fake_urlopen(request, timeout=0):
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        return _FakeResponse(
            {"choices": [{"message": {"content": '{"ok": true}'}}]}
        )

    monkeypatch.setattr(llama_runtime.urllib.request, "urlopen", fake_urlopen)
    server = LlamaServer(
        spec=LFM3_OMNI_2B,
        port=12345,
        process=_FakeProcess(),  # type: ignore[arg-type]
        log_path=tmp_path / "server.log",
    )
    text = openai_chat(
        server,
        "watch this",
        images=[b"jpeg"],
        audio=b"wav",
        max_tokens=123,
        json_mode=True,
    )
    assert text == '{"ok": true}'
    payload = captured["payload"]
    assert payload["max_tokens"] == 123
    assert payload["response_format"] == {"type": "json_object"}
    content = payload["messages"][0]["content"]
    assert content[0]["type"] == "image_url"
    assert content[1]["type"] == "input_audio"
    assert content[2] == {"type": "text", "text": "watch this"}


def test_runtime_stages_msvc_runtime_beside_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    target = tmp_path / "runtime"
    source.mkdir()
    target.mkdir()
    for name in llama_runtime.RUNTIME_DLLS:
        (source / name).write_bytes(b"dll")
    monkeypatch.setattr(
        llama_runtime, "_runtime_dll_sources", lambda: [source]
    )
    llama_runtime._stage_runtime_dlls(target)
    for name in llama_runtime.RUNTIME_DLLS:
        assert (target / name).read_bytes() == b"dll"

def test_download_failure_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llama_runtime.time, "sleep", lambda _seconds: None)
    with pytest.raises(RuntimeError, match="Download failed"):
        llama_runtime._download(
            "http://127.0.0.1:9/missing",
            tmp_path / "missing.bin",
            timeout=0.2,
        )

class _FakeProcess:
    def __init__(self, stdout=None, text: str = "") -> None:
        self._stdout = stdout
        self.terminated = False
        if stdout is not None and text:
            stdout.write(text)
            stdout.flush()

    def poll(self):
        return None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self) -> None:
        self.terminated = True


def _prepare_start_server(monkeypatch, tmp_path: Path):
    from clipper.gpu import GpuMemory, VramCheck

    snapshot = GpuMemory(
        index=0,
        name="RTX 3080",
        uuid="GPU-0",
        total_mb=10240,
        used_mb=1024,
        free_mb=9216,
    )
    monkeypatch.setattr(llama_runtime, "runtime_ready", lambda: True)
    monkeypatch.setattr(llama_runtime, "model_ready", lambda _spec: True)
    monkeypatch.setattr(llama_runtime, "runtime_server", lambda: tmp_path / "llama-server.exe")
    monkeypatch.setattr(llama_runtime, "_stage_runtime_dlls", lambda _root: None)
    monkeypatch.setattr(
        llama_runtime,
        "model_paths",
        lambda _spec: {"model": tmp_path / "model.gguf"},
    )
    monkeypatch.setattr(llama_runtime, "model_dir", lambda _spec: tmp_path)
    monkeypatch.setattr(llama_runtime, "_free_port", lambda: 12345)
    monkeypatch.setattr(
        llama_runtime,
        "check_vram",
        lambda expected_mb, **kwargs: VramCheck(
            memory=snapshot,
            expected_mb=expected_mb,
            reserve_mb=1024,
            label=kwargs.get("label", "model"),
        ),
    )
    monkeypatch.setattr(llama_runtime, "_SERVERS", {})
    return snapshot


def test_start_server_retries_once_after_cuda_oom(monkeypatch, tmp_path: Path) -> None:
    snapshot = _prepare_start_server(monkeypatch, tmp_path)
    health = iter([False, True])
    calls = []

    def fake_popen(_command, **kwargs):
        text = "CUDA error: out of memory\n" if not calls else "ready\n"
        calls.append(True)
        return _FakeProcess(kwargs.get("stdout"), text)

    monkeypatch.setattr(llama_runtime.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(llama_runtime, "_health", lambda *a, **k: next(health))
    monkeypatch.setattr(
        llama_runtime, "wait_for_vram_recovery", lambda *a, **k: snapshot
    )
    try:
        server = llama_runtime.start_server(LFM3_OMNI_2B)
        assert server.spec.id == LFM3_OMNI_2B.id
        assert len(calls) == 2
        assert llama_runtime.active_server(LFM3_OMNI_2B.id) is server
    finally:
        llama_runtime.stop_server()


def test_start_server_reports_oom_after_one_retry(monkeypatch, tmp_path: Path) -> None:
    from clipper.gpu import VramError

    _prepare_start_server(monkeypatch, tmp_path)
    calls = []

    def fake_popen(_command, **kwargs):
        calls.append(True)
        return _FakeProcess(kwargs.get("stdout"), "CUDA error: out of memory\n")

    monkeypatch.setattr(llama_runtime.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(llama_runtime, "_health", lambda *a, **k: False)
    monkeypatch.setattr(
        llama_runtime, "wait_for_vram_recovery", lambda *a, **k: None
    )
    with pytest.raises(VramError, match="out of GPU memory"):
        llama_runtime.start_server(LFM3_OMNI_2B)
    assert len(calls) == 2
    assert llama_runtime.active_server(LFM3_OMNI_2B.id) is None


def test_start_server_rejects_insufficient_free_vram(monkeypatch, tmp_path: Path) -> None:
    from clipper.gpu import GpuMemory, VramCheck, VramError

    monkeypatch.setattr(llama_runtime, "runtime_ready", lambda: True)
    monkeypatch.setattr(llama_runtime, "model_ready", lambda _spec: True)
    monkeypatch.setattr(llama_runtime, "runtime_server", lambda: tmp_path / "llama-server.exe")
    monkeypatch.setattr(llama_runtime, "_stage_runtime_dlls", lambda _root: None)
    monkeypatch.setattr(
        llama_runtime,
        "model_paths",
        lambda _spec: {"model": tmp_path / "model.gguf"},
    )
    snapshot = GpuMemory(
        index=0,
        name="RTX 3080",
        uuid="GPU-0",
        total_mb=10240,
        used_mb=7000,
        free_mb=3240,
    )
    monkeypatch.setattr(
        llama_runtime,
        "check_vram",
        lambda expected_mb, **kwargs: VramCheck(
            memory=snapshot,
            expected_mb=expected_mb,
            reserve_mb=1024,
            label=kwargs.get("label", "model"),
        ),
    )
    monkeypatch.setattr(llama_runtime, "_SERVERS", {})
    with pytest.raises(VramError, match="Insufficient free VRAM"):
        llama_runtime.start_server(LFM3_OMNI_2B)
    assert llama_runtime.active_server(LFM3_OMNI_2B.id) is None


def test_start_server_reuses_an_active_server(monkeypatch, tmp_path: Path) -> None:
    _prepare_start_server(monkeypatch, tmp_path)
    calls = []

    def fake_popen(_command, **kwargs):
        calls.append(True)
        return _FakeProcess(kwargs.get("stdout"), "ready\n")

    monkeypatch.setattr(llama_runtime.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(llama_runtime, "_health", lambda *a, **k: True)
    try:
        first = llama_runtime.start_server(LFM3_OMNI_2B)
        second = llama_runtime.start_server(LFM3_OMNI_2B)
        assert first is second
        assert len(calls) == 1
    finally:
        llama_runtime.stop_server()


def test_start_server_requires_a_random_api_key(monkeypatch, tmp_path: Path) -> None:
    _prepare_start_server(monkeypatch, tmp_path)
    commands = []

    def fake_popen(command, **kwargs):
        commands.append(command)
        return _FakeProcess()

    monkeypatch.setattr(llama_runtime.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(llama_runtime, "_health", lambda *a, **k: True)
    server = llama_runtime.start_server(LFM3_OMNI_2B)
    command = commands[0]
    assert command[command.index("--host") + 1] == "127.0.0.1"
    key = command[command.index("--api-key") + 1]
    assert key == server.api_key and len(key) >= 32
    llama_runtime._SERVERS.clear()


def test_openai_chat_sends_the_server_api_key(tmp_path: Path, monkeypatch) -> None:
    captured = {}

    def fake_urlopen(request, timeout=0):
        captured["auth"] = request.get_header("Authorization")
        return _FakeResponse({"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr(llama_runtime.urllib.request, "urlopen", fake_urlopen)
    server = LlamaServer(
        spec=LFM3_OMNI_2B,
        port=1,
        process=_FakeProcess(),  # type: ignore[arg-type]
        log_path=tmp_path / "server.log",
        api_key="secret-key",
    )
    openai_chat(server, "hi")
    assert captured["auth"] == "Bearer secret-key"


class _StubResponse:
    """A read()-able urlopen response with headers and an HTTP status."""

    def __init__(
        self,
        body: bytes,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._body = body
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk, self._body = self._body, b""
            return chunk
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _stub_download(monkeypatch, handler):
    """Route _download's urlopen through *handler* and silence retry sleeps."""

    def fake_urlopen(request, timeout=0):
        return handler(request)

    monkeypatch.setattr(llama_runtime.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(llama_runtime.time, "sleep", lambda _seconds: None)


def test_download_promotes_a_completed_part_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"runtime-archive-bytes"
    target = tmp_path / "llama-cuda.zip"
    partial = target.with_suffix(target.suffix + ".part")
    partial.write_bytes(payload)

    def fail(_request):
        raise AssertionError("a validated .part must not hit the network")

    _stub_download(monkeypatch, fail)
    result = llama_runtime._download(
        "https://example.test/llama-cuda.zip",
        target,
        expected_sha256=_sha(payload).upper(),
        expected_size=len(payload),
    )
    assert result == target
    assert target.read_bytes() == payload
    assert not partial.exists()


def test_download_promotes_a_completed_part_validated_by_size_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"size-only-runtime"
    target = tmp_path / "size-only.zip"
    partial = target.with_suffix(target.suffix + ".part")
    partial.write_bytes(payload)

    def fail(_request):
        raise AssertionError("a validated .part must not hit the network")

    _stub_download(monkeypatch, fail)
    result = llama_runtime._download(
        "https://example.test/size-only.zip",
        target,
        expected_size=len(payload),
    )
    assert result.read_bytes() == payload
    assert not partial.exists()


def test_download_rejects_corrupt_complete_part_and_starts_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"a" * 32
    target = tmp_path / "cudart.zip"
    partial = target.with_suffix(target.suffix + ".part")
    partial.write_bytes(b"b" * 32)  # exact size, wrong bytes
    requests: list[urllib.request.Request] = []

    def handler(request):
        requests.append(request)
        return _StubResponse(b"a" * 32, headers={"Content-Length": "32"})

    _stub_download(monkeypatch, handler)
    result = llama_runtime._download(
        "https://example.test/cudart.zip",
        target,
        expected_sha256=_sha(payload),
        expected_size=len(payload),
    )
    assert result == target
    assert target.read_bytes() == payload
    # The stale prefix was discarded before requesting any bytes range.
    assert "Range" not in requests[0].headers


def test_download_discards_oversized_part_and_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"z" * 16
    target = tmp_path / "oversized.zip"
    partial = target.with_suffix(target.suffix + ".part")
    partial.write_bytes(b"z" * 64)
    seen: list[str] = []

    def handler(request):
        seen.append(request.headers.get("Range", ""))
        return _StubResponse(payload, headers={"Content-Length": str(len(payload))})

    _stub_download(monkeypatch, handler)
    result = llama_runtime._download(
        "https://example.test/oversized.zip",
        target,
        expected_sha256=_sha(payload),
        expected_size=len(payload),
    )
    assert result.read_bytes() == payload
    assert seen == [""]


def test_download_resumes_a_short_part_with_a_range_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"0123456789abcdef"
    target = tmp_path / "resume.zip"
    partial = target.with_suffix(target.suffix + ".part")
    partial.write_bytes(payload[:6])
    ranges: list[str] = []

    def handler(request):
        ranges.append(request.headers.get("Range", ""))
        start = 0
        header = request.headers.get("Range")
        if header:
            start = int(header.split("=")[1].rstrip("-"))
        return _StubResponse(
            payload[start:],
            status=206 if start else 200,
            headers={"Content-Length": str(len(payload) - start)},
        )

    _stub_download(monkeypatch, handler)
    result = llama_runtime._download(
        "https://example.test/resume.zip",
        target,
        expected_sha256=_sha(payload),
        expected_size=len(payload),
    )
    assert result.read_bytes() == payload
    assert ranges == ["bytes=6-"]


def test_download_retries_from_zero_after_http_416_range_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"fresh-download"
    target = tmp_path / "stale.zip"
    partial = target.with_suffix(target.suffix + ".part")
    partial.write_bytes(b"x" * 5)
    ranges: list[str] = []

    def handler(request):
        ranges.append(request.headers.get("Range", ""))
        if request.headers.get("Range"):
            raise urllib.error.HTTPError(
                request.full_url, 416, "Range Not Satisfiable", {}, io.BytesIO()
            )
        return _StubResponse(payload, headers={"Content-Length": str(len(payload))})

    _stub_download(monkeypatch, handler)
    result = llama_runtime._download(
        "https://example.test/stale.zip",
        target,
        expected_sha256=_sha(payload),
        expected_size=len(payload),
    )
    assert result.read_bytes() == payload
    assert ranges == ["bytes=5-", ""]


def test_download_recovers_from_a_server_that_ignores_the_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"whole-file-again"
    target = tmp_path / "ignore-range.zip"
    partial = target.with_suffix(target.suffix + ".part")
    partial.write_bytes(payload[:4])

    def handler(request):
        # Status 200 even though a range was requested: resend everything.
        return _StubResponse(payload, headers={"Content-Length": str(len(payload))})

    _stub_download(monkeypatch, handler)
    result = llama_runtime._download(
        "https://example.test/ignore-range.zip",
        target,
        expected_sha256=_sha(payload),
        expected_size=len(payload),
    )
    assert result.read_bytes() == payload


def test_download_keeps_partial_when_cancelled_for_a_later_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"0123456789"
    target = tmp_path / "cancelled.zip"
    received = 0

    def progress(done: int, total: int) -> None:
        nonlocal received
        received = done

    def handler(request):
        return _StubResponse(payload, headers={"Content-Length": str(len(payload))})

    _stub_download(monkeypatch, handler)
    with pytest.raises(RuntimeError, match="cancelled"):
        llama_runtime._download(
            "https://example.test/cancelled.zip",
            target,
            expected_size=len(payload),
            progress=progress,
            cancelled=lambda: received > 0,
        )
    partial = target.with_suffix(target.suffix + ".part")
    assert partial.is_file() and partial.stat().st_size > 0
    assert not target.exists()


def test_cancelled_setup_never_starts_or_retries_a_request(tmp_path, monkeypatch) -> None:
    cancelled = True
    calls = []

    def handler(request):
        nonlocal cancelled
        calls.append(request.full_url)
        cancelled = True
        raise OSError("Transfer interrupted")

    _stub_download(monkeypatch, handler)
    target = tmp_path / "download.zip"
    url = "https://example.test/archive"
    with pytest.raises(RuntimeError, match="cancelled"):
        llama_runtime._download(url, target, cancelled=lambda: cancelled)
    assert not calls
    cancelled = False
    with pytest.raises(RuntimeError, match="cancelled"):
        llama_runtime._download(url, target, cancelled=lambda: cancelled)
    assert calls == [url]
    assert not target.exists()


def test_download_limits_bytes_to_the_pinned_size(tmp_path, monkeypatch) -> None:
    target = tmp_path / "download.zip"
    _stub_download(monkeypatch, lambda request: _StubResponse(b"oversized"))
    with pytest.raises(RuntimeError, match="exceeds the expected"):
        llama_runtime._download("https://example.test/archive", target, expected_size=3)
    assert not target.exists()
    assert all(path.stat().st_size <= 3 for path in tmp_path.iterdir())


def test_download_retries_a_complete_part_with_a_bad_hash_then_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"good-payload"
    target = tmp_path / "flaky.zip"
    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        if calls["count"] == 1:
            return _StubResponse(b"bad-payload!")
        return _StubResponse(payload, headers={"Content-Length": str(len(payload))})

    _stub_download(monkeypatch, handler)
    result = llama_runtime._download(
        "https://example.test/flaky.zip",
        target,
        expected_sha256=_sha(payload),
        expected_size=len(payload),
    )
    assert result.read_bytes() == payload
    assert calls["count"] == 2


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, data in entries.items():
            bundle.writestr(name, data)
    return buffer.getvalue()


def _prepare_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, archives: dict[str, bytes]
) -> tuple[Path, list[str]]:
    """Point install_runtime at a fake runtime root and stub RUNTIME_FILES."""

    root = tmp_path / "ai-runtime" / "llama-test"
    monkeypatch.setattr(llama_runtime, "runtime_ready", lambda: False)
    monkeypatch.setattr(llama_runtime, "runtime_root", lambda: root)
    monkeypatch.setattr(
        llama_runtime, "runtime_server", lambda: root / "llama-server.exe"
    )
    monkeypatch.setattr(llama_runtime, "_stage_runtime_dlls", lambda _root: None)
    fetched: list[str] = []

    files = []
    for name, payload in archives.items():
        files.append(
            llama_runtime.RuntimeFile(
                name=name,
                url=f"https://example.test/{name}",
                sha256=_sha(payload),
                size=len(payload),
            )
        )
    monkeypatch.setattr(llama_runtime, "RUNTIME_FILES", tuple(files))

    def fake_download(url, target, **kwargs):
        fetched.append(str(target))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archives[Path(url).name])
        return target

    monkeypatch.setattr(llama_runtime, "_download", fake_download)
    return root, fetched


def test_install_runtime_stages_on_the_destination_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archives = {
        "llama-cuda.zip": _zip_bytes(
            {
                "build/llama-server.exe": b"server",
                "build/ggml.dll": b"ggml",
            }
        ),
        "cudart.zip": _zip_bytes({"cudart/cudart64_12.dll": b"cudart"}),
    }
    root, fetched = _prepare_install(tmp_path, monkeypatch, archives)
    server = llama_runtime.install_runtime()

    assert server == root / "llama-server.exe"
    assert (root / "llama-server.exe").read_bytes() == b"server"
    assert (root / "ggml.dll").read_bytes() == b"ggml"
    assert (root / "cudart64_12.dll").read_bytes() == b"cudart"
    assert (root / ".ready").read_text(encoding="utf-8") == "ok"
    # Archives were fetched onto the destination volume, not the system temp.
    for path in fetched:
        Path(path).resolve().relative_to(root.parent.resolve())
    # Our staging directory is gone and the runtime root is intact.
    assert not any(
        entry.name.startswith(".llama-test-stage-")
        for entry in root.parent.iterdir()
    )


def test_install_runtime_keeps_a_runtime_finished_by_a_parallel_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"build/llama-server.exe": b"mine"})
    root, _ = _prepare_install(tmp_path, monkeypatch, {"llama-cuda.zip": archive})
    root.mkdir(parents=True)
    monkeypatch.setattr(
        llama_runtime,
        "runtime_ready",
        lambda: (root / ".ready").is_file()
        and (root / "llama-server.exe").is_file(),
    )

    def racing_download(url, target, **kwargs):
        # Simulate a second install finishing while this one downloads.
        (root / "llama-server.exe").write_bytes(b"theirs")
        (root / ".ready").write_text("ok", encoding="utf-8")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive)
        return target

    monkeypatch.setattr(llama_runtime, "_download", racing_download)
    server = llama_runtime.install_runtime()
    assert server == root / "llama-server.exe"
    assert server.read_bytes() == b"theirs"
    assert not any(
        entry.name.startswith(".llama-test-stage-")
        for entry in root.parent.iterdir()
    )


def test_install_runtime_failure_preserves_the_existing_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _prepare_install(
        tmp_path,
        monkeypatch,
        {"llama-cuda.zip": _zip_bytes({"bin/llama-server.exe": b"new"})},
    )
    # Pretend a working runtime is already installed but its marker was lost.
    root.mkdir(parents=True)
    (root / "llama-server.exe").write_bytes(b"old")
    (root / "keep.dll").write_bytes(b"keep")

    def failing_download(url, target, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(llama_runtime, "_download", failing_download)
    with pytest.raises(RuntimeError, match="network down"):
        llama_runtime.install_runtime()

    assert (root / "llama-server.exe").read_bytes() == b"old"
    assert (root / "keep.dll").read_bytes() == b"keep"
    assert not (root / ".ready").exists()


def test_install_runtime_rejects_zip_path_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evil = _zip_bytes({"../escape.txt": b"nope", "bin/llama-server.exe": b"server"})
    root, _ = _prepare_install(tmp_path, monkeypatch, {"llama-cuda.zip": evil})
    with pytest.raises(RuntimeError, match="unsafe path"):
        llama_runtime.install_runtime()
    assert not (tmp_path / "ai-runtime" / "escape.txt").exists()
    assert not (root / ".ready").exists()


def test_install_runtime_without_a_server_leaves_no_ready_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archives = {"llama-cuda.zip": _zip_bytes({"other/file.txt": b"x"})}
    root, _ = _prepare_install(tmp_path, monkeypatch, archives)
    with pytest.raises(RuntimeError, match="llama-server.exe"):
        llama_runtime.install_runtime()
    assert not (root / ".ready").exists()
    assert not any(
        entry.name.startswith(".llama-test-stage-")
        for entry in root.parent.iterdir()
    )
