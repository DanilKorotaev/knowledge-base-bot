"""
Local GigaAM v3 speech-to-text (optional dependency).

Backends (STT_GIGAAM_BACKEND):
  - auto           — try mlx, then transformers
  - mlx            — gigaam_mlx package (Apple Silicon)
  - transformers   — ai-sage/GigaAM-v3 via Hugging Face transformers
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

from config import config

logger = logging.getLogger(__name__)

_load_lock = threading.Lock()
_runtime: Optional["_GigaAMRuntime"] = None
_runtime_error: Optional[str] = None


class GigaAMUnavailableError(RuntimeError):
    """GigaAM is disabled, missing deps, or failed to load."""


def _truthy(value: str | bool | None) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "1", "yes", "on")


def gigaam_enabled_in_config() -> bool:
    return _truthy(getattr(config, "STT_GIGAAM_ENABLED", False))


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


class _GigaAMRuntime:
    def __init__(self, backend: str):
        self.backend = backend
        self._model: Any = None
        self._tokenizer: Any = None

    def load(self) -> None:
        if self.backend == "mlx":
            self._load_mlx()
        elif self.backend == "transformers":
            self._load_transformers()
        else:
            raise GigaAMUnavailableError(f"Unknown GigaAM backend: {self.backend}")

    def _load_mlx(self) -> None:
        try:
            from gigaam_mlx import load_model  # type: ignore
        except ImportError as exc:
            raise GigaAMUnavailableError(
                "gigaam_mlx is not installed (pip install -r requirements-gigaam.txt)"
            ) from exc

        model_type = (config.STT_GIGAAM_MLX_MODEL_TYPE or "rnnt").strip().lower()
        logger.info("Loading GigaAM via gigaam_mlx model_type=%s", model_type)
        loaded = load_model(model_type)
        if isinstance(loaded, tuple) and len(loaded) >= 2:
            self._model, self._tokenizer = loaded[0], loaded[1]
        else:
            self._model, self._tokenizer = loaded, None

    def _load_transformers(self) -> None:
        try:
            from transformers import AutoModel  # type: ignore
        except ImportError as exc:
            raise GigaAMUnavailableError(
                "transformers is not installed (pip install -r requirements-gigaam.txt)"
            ) from exc

        revision = (config.STT_GIGAAM_HF_REVISION or "e2e_rnnt").strip()
        model_id = (config.STT_GIGAAM_HF_MODEL_ID or "ai-sage/GigaAM-v3").strip()
        model_dir = (config.STT_GIGAAM_MODEL_DIR or "").strip()
        logger.info(
            "Loading GigaAM via transformers model=%s revision=%s dir=%s",
            model_id,
            revision,
            model_dir or "(hub)",
        )
        # GigaAM's FeatureExtractor builds real CPU tensors in __init__.
        # transformers 4.x puts the model on the meta device when accelerate
        # is installed (pyannote pulls it in). Stay on transformers<5, where
        # this flag still disables that path.
        load_kwargs = {
            "trust_remote_code": True,
            "low_cpu_mem_usage": False,
        }
        if model_dir:
            self._model = AutoModel.from_pretrained(model_dir, **load_kwargs)
        else:
            self._model = AutoModel.from_pretrained(
                model_id,
                revision=revision,
                **load_kwargs,
            )

    def transcribe_wav(self, wav_path: str) -> str:
        if self.backend == "mlx":
            from gigaam_mlx import transcribe  # type: ignore

            text = transcribe(self._model, self._tokenizer, wav_path)
        else:
            text = self._model.transcribe(wav_path)

        if isinstance(text, (list, tuple)):
            text = text[0] if text else ""
        if not isinstance(text, str):
            text = str(text)
        return text.strip()


def _pick_backend() -> str:
    requested = (config.STT_GIGAAM_BACKEND or "auto").strip().lower()
    if requested in ("mlx", "transformers"):
        return requested

    try:
        import gigaam_mlx  # noqa: F401

        return "mlx"
    except ImportError:
        pass
    try:
        import transformers  # noqa: F401

        return "transformers"
    except ImportError as exc:
        raise GigaAMUnavailableError(
            "No GigaAM backend importable (need gigaam_mlx or transformers)"
        ) from exc


def get_runtime() -> _GigaAMRuntime:
    """Lazy singleton; raises GigaAMUnavailableError if not usable."""
    global _runtime, _runtime_error

    if not gigaam_enabled_in_config():
        raise GigaAMUnavailableError("STT_GIGAAM_ENABLED is false")

    if _runtime is not None:
        return _runtime
    if _runtime_error is not None:
        raise GigaAMUnavailableError(_runtime_error)

    with _load_lock:
        if _runtime is not None:
            return _runtime
        if _runtime_error is not None:
            raise GigaAMUnavailableError(_runtime_error)
        try:
            if not ffmpeg_available():
                raise GigaAMUnavailableError("ffmpeg not found in PATH")
            backend = _pick_backend()
            runtime = _GigaAMRuntime(backend)
            runtime.load()
            _runtime = runtime
            logger.info("GigaAM runtime ready backend=%s", backend)
            return _runtime
        except Exception as exc:
            _runtime_error = str(exc)
            logger.warning("GigaAM unavailable: %s", _runtime_error)
            raise GigaAMUnavailableError(_runtime_error) from exc


def probe_gigaam() -> dict[str, Any]:
    """Non-throwing capability snapshot for /api/capabilities/stt."""
    enabled = gigaam_enabled_in_config()
    info: dict[str, Any] = {
        "id": "gigaam",
        "available": False,
        "offline": True,
        "enabled": enabled,
        "ffmpeg": ffmpeg_available(),
    }
    if not enabled:
        info["reason"] = "disabled"
        return info
    if not ffmpeg_available():
        info["reason"] = "ffmpeg_missing"
        return info
    try:
        runtime = get_runtime()
        info["available"] = True
        info["backend"] = runtime.backend
    except GigaAMUnavailableError as exc:
        info["reason"] = str(exc)
    return info


def reset_runtime_for_tests() -> None:
    global _runtime, _runtime_error
    with _load_lock:
        _runtime = None
        _runtime_error = None


async def _run_ffmpeg_to_wav(src: Path, dst: Path) -> None:
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(src),
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(dst),
    ]

    def _run() -> None:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"ffmpeg failed ({completed.returncode}): {completed.stderr[-500:]}"
            )

    await asyncio.to_thread(_run)


async def ensure_wav_16k_mono(audio_file_path: str) -> tuple[str, Optional[str]]:
    """
    Return (wav_path, temp_dir_to_cleanup_or_None).
    If input is already .wav, still re-encode to 16 kHz mono for model consistency.
    """
    src = Path(audio_file_path)
    tmp_dir = tempfile.mkdtemp(prefix="gigaam-wav-")
    dst = Path(tmp_dir) / "audio_16k_mono.wav"
    await _run_ffmpeg_to_wav(src, dst)
    return str(dst), tmp_dir


async def transcribe_with_gigaam(audio_file_path: str) -> dict[str, Any]:
    """
    Transcribe a local audio file with GigaAM.

    Returns dict: text, language, provider, backend, duration_ms
    """
    started = time.perf_counter()
    runtime = get_runtime()
    wav_path, tmp_dir = await ensure_wav_16k_mono(audio_file_path)
    try:
        text = await asyncio.to_thread(runtime.transcribe_wav, wav_path)
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    duration_ms = int((time.perf_counter() - started) * 1000)
    if not text:
        raise RuntimeError("GigaAM returned empty transcription")

    return {
        "text": text,
        "language": "ru",
        "provider": "gigaam",
        "backend": runtime.backend,
        "duration_ms": duration_ms,
    }
