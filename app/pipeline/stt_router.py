"""Streaming Speech-to-Text providers (Deepgram Live WS, OpenAI, Local Faster-Whisper)."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlencode

import numpy as np
import websockets
from openai import AsyncOpenAI

from app.pipeline.audio_utils import pcm16_to_wav

logger = logging.getLogger("uvicorn.error")

_WHISPER_CACHE: dict[str, Any] = {}
_WHISPER_LOCK = threading.Lock()
_CUDA_DLL_REGISTERED = False
_SUPPORTED_WHISPER_MODELS = {"tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"}
DEFAULT_WHISPER_PROMPT = (
    "Ariana, clínica, cita médica, agendamiento, consulta, especialidad, oftalmología, odontología."
)

TranscriptCallback = Callable[[str, int], Awaitable[None]]
SpeechStartedCallback = Callable[[], Awaitable[None]]
ErrorCallback = Callable[[str], Awaitable[None]]


class DeepgramLiveStt:
    """Persistent WebSocket client streaming 16kHz PCM16 audio to Deepgram."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "nova-3",
        language: str = "es-419",
        endpointing_ms: int = 300,
        on_speech_started: Optional[SpeechStartedCallback] = None,
        on_final_transcript: Optional[TranscriptCallback] = None,
        on_error: Optional[ErrorCallback] = None,
    ) -> None:
        self.api_key = api_key
        self.model = model or "nova-3"
        self.language = language or "es-419"
        self.endpointing_ms = max(150, int(endpointing_ms))
        self.on_speech_started = on_speech_started
        self.on_final_transcript = on_final_transcript
        self.on_error = on_error

        self._ws: Optional[websockets.ClientConnection] = None
        self._recv_task: Optional[asyncio.Task[None]] = None
        self._keepalive_task: Optional[asyncio.Task[None]] = None
        self._closed = False
        self._utterance_parts: list[str] = []
        self._speech_ended_at: float | None = None

    async def connect(self) -> None:
        params = urlencode(
            {
                "model": self.model,
                "language": self.language,
                "encoding": "linear16",
                "sample_rate": "16000",
                "channels": "1",
                "interim_results": "true",
                "endpointing": str(self.endpointing_ms),
                "utterance_end_ms": "700",
                "vad_events": "true",
                "smart_format": "true",
            }
        )
        url = f"wss://api.deepgram.com/v1/listen?{params}"
        self._ws = await websockets.connect(
            url,
            additional_headers={"Authorization": f"Token {self.api_key}"},
            ping_interval=15,
            ping_timeout=10,
        )
        self._recv_task = asyncio.create_task(self._receive_loop())
        self._keepalive_task = asyncio.create_task(self._keepalive_loop())

    async def send_pcm16_16k(self, pcm_bytes: bytes) -> None:
        if self._closed or not self._ws or not pcm_bytes:
            return
        await self._ws.send(pcm_bytes)

    def mark_vad_speech_ended(self) -> None:
        self._speech_ended_at = time.monotonic()

    async def _keepalive_loop(self) -> None:
        try:
            while not self._closed and self._ws:
                await asyncio.sleep(8)
                if self._ws and not self._closed:
                    await self._ws.send(json.dumps({"type": "KeepAlive"}))
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def _receive_loop(self) -> None:
        assert self._ws is not None
        try:
            async for message in self._ws:
                if self._closed:
                    break
                if not isinstance(message, str):
                    continue
                payload = json.loads(message)
                msg_type = payload.get("type")

                if msg_type == "SpeechStarted":
                    if self.on_speech_started:
                        await self.on_speech_started()
                    continue

                if msg_type == "Results":
                    alt = ((payload.get("channel") or {}).get("alternatives") or [{}])[0]
                    transcript = str(alt.get("transcript") or "").strip()
                    is_final = bool(payload.get("is_final"))
                    speech_final = bool(payload.get("speech_final"))

                    if is_final and transcript:
                        self._utterance_parts.append(transcript)

                    if speech_final and self._utterance_parts:
                        await self._flush_utterance()
                    continue

                if msg_type == "UtteranceEnd" and self._utterance_parts:
                    await self._flush_utterance()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if not self._closed and self.on_error:
                await self.on_error(f"Deepgram stream error: {exc}")

    async def _flush_utterance(self) -> None:
        full_text = " ".join(part for part in self._utterance_parts if part).strip()
        self._utterance_parts.clear()
        if not full_text or not self.on_final_transcript:
            return
        stt_ms = 0
        if self._speech_ended_at is not None:
            stt_ms = max(1, int((time.monotonic() - self._speech_ended_at) * 1000))
            self._speech_ended_at = None
        await self.on_final_transcript(full_text, stt_ms)

    async def close(self) -> None:
        self._closed = True
        for task in (self._keepalive_task, self._recv_task):
            if task and not task.done():
                task.cancel()
        if self._ws:
            try:
                await self._ws.send(json.dumps({"type": "CloseStream"}))
            except Exception:
                pass
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None


async def transcribe_segment_openai(
    *,
    api_key: str,
    pcm16_16k: bytes,
    language: str = "es",
    model: str = "gpt-4o-mini-transcribe",
) -> tuple[str, int]:
    """Fallback segmented STT using OpenAI when Deepgram is not configured."""
    started = time.monotonic()
    wav_bytes = pcm16_to_wav(pcm16_16k, sample_rate=16000)
    bio = io.BytesIO(wav_bytes)
    bio.name = "turn.wav"

    iso_lang = (language or "es").split("-")[0].lower()
    client = AsyncOpenAI(api_key=api_key)
    resp = await client.audio.transcriptions.create(
        model=model,
        file=bio,
        language=iso_lang,
        temperature=0,
    )
    elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
    return str(getattr(resp, "text", "") or "").strip(), elapsed_ms


def normalize_whisper_model(model: str) -> str:
    """Resolve user-configured model into a supported Faster-Whisper size."""
    clean = (model or "").strip().lower()
    if clean in _SUPPORTED_WHISPER_MODELS:
        return clean
    if clean.endswith("-q8") or clean.endswith("-int8"):
        candidate = clean.rsplit("-", 1)[0]
        if candidate in _SUPPORTED_WHISPER_MODELS:
            return candidate
    return "base"


def _whisper_download_root(models_dir: Path | None = None) -> Path:
    if models_dir is not None:
        root = models_dir / "whisper"
        root.mkdir(parents=True, exist_ok=True)
        return root
    env_dir = Path(os.environ.get("VOZLAB_MODELS_DIR", "/app/models")) / "whisper"
    if env_dir.parent.exists():
        env_dir.mkdir(parents=True, exist_ok=True)
        return env_dir
    fallback = Path("./data/models/whisper")
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _register_windows_cuda_dll_dirs() -> None:
    """Register pip-installed NVIDIA CUDA/cuDNN DLL folders on Windows so ctranslate2 finds them."""
    global _CUDA_DLL_REGISTERED
    if _CUDA_DLL_REGISTERED or sys.platform != "win32":
        _CUDA_DLL_REGISTERED = True
        return
    _CUDA_DLL_REGISTERED = True

    candidate_roots = [Path(p) for p in sys.path if p]
    for root in candidate_roots:
        nvidia_dir = root / "nvidia"
        if not nvidia_dir.is_dir():
            continue
        for bin_dir in nvidia_dir.glob("*/bin"):
            if not bin_dir.is_dir():
                continue
            bin_str = str(bin_dir)
            try:
                if hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(bin_str)
            except OSError:
                pass
            if bin_str not in os.environ.get("PATH", ""):
                os.environ["PATH"] = bin_str + os.pathsep + os.environ.get("PATH", "")


def resolve_whisper_device_and_compute() -> tuple[str, str]:
    """Select CUDA float16 automatically when an NVIDIA GPU is available, else CPU int8."""
    _register_windows_cuda_dll_dirs()
    requested_device = os.environ.get("VOZLAB_STT_DEVICE", "auto").strip().lower()
    requested_compute = os.environ.get("VOZLAB_STT_COMPUTE_TYPE", "auto").strip().lower()

    if requested_device == "cpu":
        return "cpu", (requested_compute if requested_compute != "auto" else "int8")

    has_cuda = False
    try:
        import ctranslate2

        has_cuda = ctranslate2.get_cuda_device_count() > 0
    except Exception:
        has_cuda = False

    if requested_device == "cuda" or (requested_device == "auto" and has_cuda):
        return "cuda", (requested_compute if requested_compute != "auto" else "float16")

    return "cpu", (requested_compute if requested_compute != "auto" else "int8")


def _get_whisper_model(model_size: str, models_dir: Path | None = None) -> Any:
    resolved = normalize_whisper_model(model_size)
    # Disable HF Xet transport by default so large model.bin downloads over standard HTTPS without stalling.
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    with _WHISPER_LOCK:
        cached = _WHISPER_CACHE.get(resolved)
        if cached is not None:
            return cached

        device, compute_type = resolve_whisper_device_and_compute()
        from faster_whisper import WhisperModel

        download_root = str(_whisper_download_root(models_dir))
        threads = min(4, max(1, os.cpu_count() or 2))

        if device == "cuda":
            try:
                instance = WhisperModel(
                    resolved,
                    device="cuda",
                    compute_type=compute_type,
                    download_root=download_root,
                )
                logger.info("[vozlab:stt] Faster-Whisper '%s' cargado en GPU CUDA (%s)", resolved, compute_type)
                _WHISPER_CACHE[resolved] = instance
                return instance
            except Exception as exc:
                logger.warning(
                    "[vozlab:stt] No se pudo inicializar Whisper en CUDA (%s); usando CPU int8: %s",
                    compute_type,
                    exc,
                )

        instance = WhisperModel(
            resolved,
            device="cpu",
            compute_type="int8",
            cpu_threads=threads,
            download_root=download_root,
        )
        logger.info("[vozlab:stt] Faster-Whisper '%s' cargado en CPU (int8)", resolved)
        _WHISPER_CACHE[resolved] = instance
        return instance


def filter_whisper_segments(segments: Any) -> str:
    """Filter out low-confidence or high-no-speech-probability Whisper hallucinations."""
    accepted: list[str] = []
    for seg in segments:
        txt = str(getattr(seg, "text", "") or "").strip()
        if not txt:
            continue
        no_speech_prob = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
        avg_logprob = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
        compression_ratio = float(getattr(seg, "compression_ratio", 1.0) or 1.0)
        if no_speech_prob > 0.65:
            continue
        if avg_logprob < -1.15:
            continue
        if compression_ratio > 2.4:
            continue
        accepted.append(txt)
    return " ".join(accepted).strip()


def _transcribe_local_sync(
    pcm16_16k: bytes,
    model_size: str,
    language: str,
    models_dir: Path | None,
) -> tuple[str, int]:
    started = time.monotonic()
    samples = np.frombuffer(pcm16_16k, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size < 3200:
        return "", 1
    model = _get_whisper_model(model_size, models_dir=models_dir)
    iso_lang = (language or "es").split("-")[0].lower()
    initial_prompt = os.environ.get("VOZLAB_WHISPER_PROMPT", DEFAULT_WHISPER_PROMPT).strip() or None
    segments, _ = model.transcribe(
        samples,
        language=iso_lang or "es",
        beam_size=1,
        best_of=1,
        temperature=0.0,
        vad_filter=False,
        condition_on_previous_text=False,
        initial_prompt=initial_prompt,
        no_speech_threshold=0.6,
        log_prob_threshold=-1.0,
    )
    text = filter_whisper_segments(segments)
    elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
    return text, elapsed_ms


async def transcribe_segment_local(
    *,
    pcm16_16k: bytes,
    model_size: str = "base",
    language: str = "es",
    models_dir: Path | None = None,
) -> tuple[str, int]:
    """Local zero-cost Faster-Whisper transcription executed off the event loop."""
    return await asyncio.to_thread(_transcribe_local_sync, pcm16_16k, model_size, language, models_dir)


def decode_audio_bytes_to_float32_16k(audio_bytes: bytes) -> np.ndarray:
    """Decode any audio container (ogg/opus, webm, mp3, wav, m4a) to 16kHz mono float32 via PyAV."""
    import av

    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    chunks: list[np.ndarray] = []

    with av.open(io.BytesIO(audio_bytes), mode="r") as container:
        audio_stream = next((s for s in container.streams if s.type == "audio"), None)
        if audio_stream is None:
            return np.zeros(0, dtype=np.float32)

        for frame in container.decode(audio_stream):
            resampled_frames = resampler.resample(frame)
            if not isinstance(resampled_frames, list):
                resampled_frames = [resampled_frames] if resampled_frames is not None else []
            for rf in resampled_frames:
                arr = rf.to_ndarray()
                if arr.size > 0:
                    chunks.append(arr.reshape(-1).astype(np.int16, copy=False))

        flushed = resampler.resample(None)
        if not isinstance(flushed, list):
            flushed = [flushed] if flushed is not None else []
        for rf in flushed:
            arr = rf.to_ndarray()
            if arr.size > 0:
                chunks.append(arr.reshape(-1).astype(np.int16, copy=False))

    if not chunks:
        return np.zeros(0, dtype=np.float32)

    pcm16 = np.concatenate(chunks)
    return pcm16.astype(np.float32) / 32768.0


def _transcribe_audio_bytes_local_with_meta_sync(
    audio_bytes: bytes,
    model_size: str,
    language: str,
    prompt: str,
    models_dir: Path | None,
) -> tuple[str, int, str, float]:
    started = time.monotonic()
    resolved_model = normalize_whisper_model(model_size)
    samples = decode_audio_bytes_to_float32_16k(audio_bytes)
    duration_seconds = round(float(samples.size) / 16000.0, 2) if samples.size > 0 else 0.0
    if samples.size < 1600:
        return "", max(1, int((time.monotonic() - started) * 1000)), resolved_model, duration_seconds

    model = _get_whisper_model(resolved_model, models_dir=models_dir)
    iso_lang = (language or "es").split("-")[0].lower()
    initial_prompt = (prompt or os.environ.get("VOZLAB_WHISPER_PROMPT", DEFAULT_WHISPER_PROMPT)).strip() or None
    segments, _ = model.transcribe(
        samples,
        language=iso_lang or "es",
        beam_size=2,
        best_of=1,
        temperature=0.0,
        vad_filter=True,
        condition_on_previous_text=False,
        initial_prompt=initial_prompt,
        no_speech_threshold=0.6,
        log_prob_threshold=-1.0,
    )
    text = filter_whisper_segments(segments)
    elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
    return text, elapsed_ms, resolved_model, duration_seconds


def estimate_audio_duration_seconds(audio_bytes: bytes) -> float:
    """Measure real audio duration in seconds via PyAV decoding (0.0 if unreadable)."""
    try:
        samples = decode_audio_bytes_to_float32_16k(audio_bytes)
        return round(float(samples.size) / 16000.0, 2) if samples.size > 0 else 0.0
    except Exception:
        return 0.0


async def transcribe_audio_bytes_local_with_meta(
    *,
    audio_bytes: bytes,
    model_size: str = "large-v3-turbo",
    language: str = "es",
    prompt: str = "",
    models_dir: Path | None = None,
) -> tuple[str, int, str, float]:
    """Transcribe any audio container and return (text, elapsed_ms, resolved_model, duration_seconds)."""
    return await asyncio.to_thread(
        _transcribe_audio_bytes_local_with_meta_sync,
        audio_bytes,
        model_size,
        language,
        prompt,
        models_dir,
    )


async def transcribe_audio_bytes_local(
    *,
    audio_bytes: bytes,
    model_size: str = "large-v3-turbo",
    language: str = "es",
    prompt: str = "",
    models_dir: Path | None = None,
) -> tuple[str, int, str]:
    """Transcribe any audio container (ogg, opus, webm, mp3, wav, m4a) using hot Faster-Whisper."""
    text, elapsed_ms, resolved_model, _ = await transcribe_audio_bytes_local_with_meta(
        audio_bytes=audio_bytes,
        model_size=model_size,
        language=language,
        prompt=prompt,
        models_dir=models_dir,
    )
    return text, elapsed_ms, resolved_model


async def transcribe_audio_bytes_openai(
    *,
    api_key: str,
    audio_bytes: bytes,
    filename: str = "audio.ogg",
    language: str = "es",
    model: str = "gpt-4o-mini-transcribe",
) -> tuple[str, int]:
    """Transcribe uploaded audio bytes using OpenAI audio transcriptions API."""
    started = time.monotonic()
    bio = io.BytesIO(audio_bytes)
    bio.name = filename or "audio.ogg"
    iso_lang = (language or "es").split("-")[0].lower()
    client = AsyncOpenAI(api_key=api_key)
    resp = await client.audio.transcriptions.create(
        model=model,
        file=bio,
        language=iso_lang or "es",
        temperature=0,
    )
    elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
    return str(getattr(resp, "text", "") or "").strip(), elapsed_ms


def warmup_local_stt(model_size: str = "base", models_dir: Path | None = None) -> None:
    """Preload Faster-Whisper model weights into memory."""
    _get_whisper_model(model_size, models_dir=models_dir)
