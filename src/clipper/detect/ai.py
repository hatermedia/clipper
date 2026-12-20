"""Local vision-language model access for the AI director.

The director is Clipper's only highlight path. It looks at full-clip windows
with frames, transcript, HUD, and audio signals, then decides what to keep.
Managed models run locally. A configured server receives analysis inputs
and may be on a different machine.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Sequence

from ..config import DetectionSettings
from ..ffmpeg import MEDIA_SAMPLE_VERSION
from ..gpu import VramError

OLLAMA_URL = os.environ.get("CLIPPER_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
DEFAULT_MODEL = "qwen2.5vl:7b"
VISION_MODEL_FAMILIES = ("gemma3", "qwen2.5vl", "qwen3-vl")
_RUNTIME_SERVERS: dict[str, Any] = {}
_RUNTIME_MAIN: str | None = None
_EXTERNAL_URL = ""
_EXTERNAL_MODEL = ""


def is_supported_vision_model(name: str) -> bool:
    """True only for model families the Director is built and tested around."""

    lowered = name.strip().lower()
    if not lowered or "qwen2.5vl:3b" in lowered:
        return False
    family = lowered.split(":", 1)[0]
    return family in VISION_MODEL_FAMILIES


def num_gpu_for(model: str) -> int:
    # Full offload of the 3B Qwen vision model emits garbage tokens on some
    # CUDA setups. A partial offload is correct and still keeps most layers on
    # the GPU, which matters for 6 GB cards.
    if "qwen2.5vl:3b" in model.lower():
        return 20
    return 99
FAST_MODEL = "gemma3:4b"
DEEP_MODEL = "qwen3-vl:4b"
PROMPT_VERSION = "valorant-v5"
AI_CROP = (0.10, 0.08, 0.80, 0.84)
AI_HUD_CROP = (0.10, 0.0, 0.88, 0.26)
AI_FRAME_WIDTH = 512
AI_HUD_WIDTH = 768
ProgressFn = Callable[[float, str], None]


class AIError(RuntimeError):
    """The local AI reviewer is unavailable or returned an unusable response."""


def _get_json(path: str, timeout: float = 4.0) -> dict[str, Any]:
    request = urllib.request.Request(f"{OLLAMA_URL}{path}", headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def ollama_status(timeout: float = 4.0) -> dict[str, Any]:
    try:
        payload = _get_json("/api/tags", timeout=timeout)
        models = [str(item.get("name", "")) for item in payload.get("models", [])]
        return {"ok": True, "models": models, "error": None}
    except Exception as exc:
        return {"ok": False, "models": [], "error": str(exc)}


def model_available(model: str) -> bool:
    status = ollama_status()
    if not status["ok"]:
        return False
    wanted = model.lower()
    wanted_base, _, wanted_tag = wanted.partition(":")
    for item in status["models"]:
        name = item.lower()
        if name == wanted:
            return True
        base, _, tag = name.partition(":")
        if base == wanted_base and (not wanted_tag or wanted_tag == tag):
            return True
    return False


def unload_model(model: str, timeout: float = 8.0) -> bool:
    """Ask Ollama to release the model's VRAM immediately."""

    if model.startswith("server:"):
        return False
    payload = {"model": model, "prompt": "", "keep_alive": 0, "stream": False}
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(200)
        return True
    except Exception:
        return False


def configure_runtime(
    settings: DetectionSettings,
    *,
    main: bool = True,
    ears: bool = True,
) -> str:
    """Start the managed llama.cpp servers this scan needs.

    The vision model and the Omni ears model are independent. That lets a
    strong vision model (Ollama) work with the fast LFM3 ears model, or lets two
    GGUF models run side by side when there is enough VRAM. Low-power mode uses
    the ``main`` and ``ears`` switches to keep only one of them resident.
    Returns ``llamacpp`` when the *vision* model runs through the runtime.
    """

    global _RUNTIME_SERVERS, _RUNTIME_MAIN, _EXTERNAL_URL, _EXTERNAL_MODEL
    try:
        from .llama_runtime import (
            model_ready,
            model_spec,
            runtime_ready,
            start_server,
            stop_server,
        )
    except Exception as exc:
        _RUNTIME_SERVERS = {}
        _RUNTIME_MAIN = None
        _EXTERNAL_MODEL = _EXTERNAL_URL = ""
        if settings.ai_model.startswith("server:") or settings.ai_runtime != "ollama":
            raise AIError("Could not load the configured AI runtime.") from exc
        return "ollama"
    external = main and settings.ai_model.startswith("server:")
    _EXTERNAL_MODEL = settings.ai_model if external else ""
    _EXTERNAL_URL = settings.ai_server_url.strip() if external else ""
    if external and not _EXTERNAL_URL:
        _EXTERNAL_MODEL = ""
        raise AIError("The local server URL is missing. Reconnect it in AI Setup.")
    if external:
        from ..config import normalize_server_url

        try:
            _EXTERNAL_URL = normalize_server_url(_EXTERNAL_URL)
        except ValueError as exc:
            _EXTERNAL_URL = ""
            _EXTERNAL_MODEL = ""
            raise AIError(str(exc)) from exc
    wants_llama = settings.ai_runtime in {"auto", "llamacpp"}
    if not wants_llama and not external:
        stop_server()
        _RUNTIME_SERVERS = {}
        _RUNTIME_MAIN = None
        return "ollama"
    main_spec = model_spec(settings.ai_model) if main and not external else None
    ears_spec = (
        model_spec(settings.ai_ears_model) if settings.ai_ears and ears else None
    )
    if ears_spec is not None and not ears_spec.audio:
        from .llama_runtime import LFM3_OMNI_2B

        ears_spec = LFM3_OMNI_2B
    if ears_spec is not None and ears_spec.id == (main_spec.id if main_spec else ""):
        ears_spec = None
    needed = {
        spec.id
        for spec in (main_spec, ears_spec)
        if spec is not None and spec.engine == "llamacpp"
    }
    for stale in list(_RUNTIME_SERVERS):
        if stale not in needed:
            stop_server(stale)
            _RUNTIME_SERVERS.pop(stale, None)

    def run(spec, required: bool = False) -> bool:
        if (
            not wants_llama
            or spec is None
            or spec.engine != "llamacpp"
            or not runtime_ready()
            or not model_ready(spec)
        ):
            return False
        try:
            _RUNTIME_SERVERS[spec.id] = start_server(spec)
            return True
        except VramError:
            _RUNTIME_SERVERS.pop(spec.id, None)
            raise
        except Exception:
            _RUNTIME_SERVERS.pop(spec.id, None)
            if required and settings.ai_runtime == "llamacpp":
                raise
            return False

    try:
        main_started = run(main_spec, required=main and not external)
    except VramError:
        _RUNTIME_MAIN = None
        raise
    run(ears_spec)
    _RUNTIME_MAIN = main_spec.id if main_started and main_spec else None
    if (
        main
        and not external
        and settings.ai_runtime == "llamacpp"
        and not main_started
    ):
        stop_server()
        _RUNTIME_SERVERS = {}
        raise AIError(
            f"{settings.ai_model!r} is not downloaded for the managed runtime."
        )
    if external:
        return "server"
    return "llamacpp" if main_started else "ollama"


def runtime_name() -> str:
    if _EXTERNAL_MODEL:
        return "server"
    return "llamacpp" if _RUNTIME_MAIN is not None else "ollama"


def _runtime_key(model: str) -> str:
    try:
        from .llama_runtime import model_spec

        spec = model_spec(model)
        if spec is not None:
            return spec.id
    except Exception:
        pass
    return model.strip().lower()


def runtime_active(model: str) -> bool:
    return _runtime_key(model) in _RUNTIME_SERVERS


def model_cache_identity(
    model: str,
    endpoint: str | None = None,
    runtime: str | None = None,
) -> str:
    """Stable identity of the backend that actually answers ``model``.

    Cache entries must not be shared between a managed llama.cpp model and an
    ``ollama pull`` of the same name, nor between two ``server:`` routes that
    happen to expose the same model id. The external endpoint is folded in as a
    digest so the same route always hits its cache while the URL never appears
    in a file name or message. A managed model is identified by its spec, never
    by the ephemeral port its server happened to bind.
    """

    name = str(model or "").strip()
    if name.startswith("server:"):
        if endpoint is not None:
            raw = str(endpoint).strip()
        elif name == _EXTERNAL_MODEL:
            raw = _EXTERNAL_URL.strip()
        else:
            raw = ""
        if raw:
            from ..config import normalize_server_url

            try:
                route = normalize_server_url(raw)
            except ValueError:
                route = raw.rstrip("/")
            digest = hashlib.sha256(route.encode("utf-8")).hexdigest()[:16]
            return f"server:{name}:{digest}"
        return f"server:{name}"
    try:
        from .llama_runtime import model_spec

        spec = model_spec(name)
    except Exception:
        spec = None
    # "ollama" is an explicit user choice: even a model id that also exists as
    # a bundled spec is answered by the Ollama daemon in that mode.
    if spec is not None and spec.engine == "llamacpp" and runtime != "ollama":
        return f"llamacpp:{spec.id}"
    route = OLLAMA_URL.rstrip("/")
    digest = hashlib.sha256(route.encode("utf-8")).hexdigest()[:16]
    return f"ollama:{name.lower()}:{digest}"


def stop_runtime() -> None:
    global _RUNTIME_SERVERS, _RUNTIME_MAIN, _EXTERNAL_URL, _EXTERNAL_MODEL
    _EXTERNAL_URL = ""
    _EXTERNAL_MODEL = ""
    if not _RUNTIME_SERVERS:
        _RUNTIME_MAIN = None
        return
    try:
        from .llama_runtime import stop_server

        stop_server()
    except Exception:
        pass
    _RUNTIME_SERVERS = {}
    _RUNTIME_MAIN = None


def _image_bytes(value: str | bytes) -> bytes:
    if isinstance(value, bytes):
        return value
    return base64.b64decode(value)


def chat(
    model: str,
    prompt: str,
    *,
    images: Sequence[str | bytes] = (),
    audio: bytes | None = None,
    runtime: str | None = None,
    timeout: float = 300.0,
    num_predict: int = 700,
    num_ctx: int = 4096,
    temperature: float = 0.1,
) -> dict[str, Any]:
    """Ask the active local model and parse its JSON answer.

    The same call works for Ollama vision models and the managed llama.cpp
    omni model. Audio is sent through ``input_audio`` on llama.cpp and through
    the ``images`` list on Ollama, which is where its audio models expect WAV
    bytes.
    """

    if model.startswith("server:") or runtime == "server":
        if not _EXTERNAL_URL or model != _EXTERNAL_MODEL or runtime not in (None, "server"):
            raise AIError("The selected server is no longer connected. Reconnect it in AI Setup.")
        from .llama_runtime import openai_chat_base

        try:
            text = openai_chat_base(
                _EXTERNAL_URL,
                model.split(":", 1)[1] if ":" in model else model,
                prompt,
                images=[_image_bytes(value) for value in images],
                audio=audio,
                max_tokens=num_predict,
                timeout=timeout,
                json_mode=True,
                label="Local server",
            )
        except Exception as exc:
            raise AIError(f"Local server model failed: {exc}") from exc
        return _parse_json(text)

    server = _RUNTIME_SERVERS.get(_runtime_key(model))
    if runtime == "llamacpp" and server is None:
        raise AIError("The selected managed model is no longer running. Check AI Setup.")
    if runtime == "ollama" and server is not None:
        raise AIError("The AI runtime changed during the scan. Restart the scan.")
    if server is not None:
        from .llama_runtime import openai_chat

        try:
            text = openai_chat(
                server,
                prompt,
                images=[_image_bytes(value) for value in images],
                audio=audio,
                max_tokens=num_predict,
                timeout=timeout,
                json_mode=True,
            )
        except Exception as exc:
            raise AIError(f"Local omni model failed: {exc}") from exc
        return _parse_json(text)

    payload_images = [
        value
        if isinstance(value, str)
        else base64.b64encode(value).decode("ascii")
        for value in images
    ]
    if audio is not None:
        payload_images.append(base64.b64encode(audio).decode("ascii"))
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": prompt,
                **({"images": payload_images} if payload_images else {}),
            }
        ],
        "stream": False,
        "format": "json",
        "options": {
            "temperature": temperature,
            "num_predict": num_predict,
            "num_ctx": num_ctx,
            "num_gpu": num_gpu_for(model),
            "repeat_penalty": 1.25,
            "repeat_last_n": 64,
        },
        "keep_alive": "10m",
    }
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        body = exc.read(800).decode("utf-8", errors="replace")
        raise AIError(f"Ollama HTTP {exc.code}: {body}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AIError(f"Ollama returned malformed JSON: {exc}") from exc
    except Exception as exc:
        raise AIError(f"Ollama request failed: {exc}") from exc
    if not isinstance(data, dict):
        raise AIError("Ollama returned an unexpected response")
    message = data.get("message")
    if not isinstance(message, dict):
        raise AIError("Ollama returned no message object")
    content = str(message.get("content") or "").strip()
    if not content:
        raise AIError("The local model returned an empty response")
    return _parse_json(content)


def _cache_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    path = base / "Clipper" / "ai-cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cached_verdict(key: Path) -> dict[str, Any] | None:
    """A damaged or incomplete cache entry must not abort a new scan."""
    try:
        value = json.loads(key.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def model_flag(value: object) -> bool | None:
    """Accept JSON booleans and their text equivalents, never truthiness."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return {"true": True, "false": False}.get(value.strip().lower())
    return None


def _cache_key(video: Path, peak: float, model: str, game: str) -> Path:
    try:
        mtime = video.stat().st_mtime
    except OSError:
        mtime = 0
    identity = model_cache_identity(model)
    raw = (
        f"{video.resolve()}|{mtime}|{peak:.2f}|{identity}|{game}|"
        f"{PROMPT_VERSION}|{MEDIA_SAMPLE_VERSION}"
    )
    return _cache_dir() / (hashlib.sha256(raw.encode()).hexdigest()[:24] + ".json")


def _parse_json(text: str) -> dict[str, Any]:
    cleaned = text.strip().replace("```json", "").replace("```", "").strip()
    start = cleaned.find("{")
    if start < 0:
        raise AIError("The model did not return JSON")
    try:
        value, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    except json.JSONDecodeError as exc:
        raise AIError(f"Could not parse AI JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise AIError("AI response was not a JSON object")
    return value
