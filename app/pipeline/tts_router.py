"""Streaming Text-to-Speech router (ElevenLabs, Cartesia, OpenAI TTS, Local Piper)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import threading
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import websockets
from openai import AsyncOpenAI

from app.pipeline.audio_utils import pcm16_to_wav, resample_pcm16

_PIPER_CACHE: dict[str, Any] = {}
_PIPER_LOCK = threading.Lock()

ELEVENLABS_VOICE_ALIASES = {
    "es_female_warm": "EXAVITQu4vr4xnSDxMaL",
    "es_female_pro": "21m00Tcm4TlvDq8ikWAM",
    "es_male_neutral": "ErXwobaYiN019PkySvjV",
    "marin": "EXAVITQu4vr4xnSDxMaL",
    "nova": "EXAVITQu4vr4xnSDxMaL",
}

CARTESIA_VOICE_ALIASES = {
    "cartesia_es_female": "694f9389-aac1-45b6-b726-9d9369183238",
    "cartesia_es_male": "a0e99841-438c-4a64-b679-ae501e7d6091",
    "es_female_warm": "694f9389-aac1-45b6-b726-9d9369183238",
    "marin": "694f9389-aac1-45b6-b726-9d9369183238",
}

PIPER_VOICE_ALIASES = {
    "es_MX-claude-high": "es_MX-claude-high",
    "es_AR-daniela-high": "es_AR-daniela-high",
    "es_MX-ald-medium": "es_MX-ald-medium",
    "es_ES-davefx-medium": "es_ES-davefx-medium",
    "es_ES-sharvard-medium": "es_ES-sharvard-medium",
    "piper_es_female": "es_MX-claude-high",
    "piper_es_ar": "es_AR-daniela-high",
    "piper_es_male": "es_MX-ald-medium",
    "es_female_warm": "es_MX-claude-high",
    "es_female_pro": "es_AR-daniela-high",
    "es_male_neutral": "es_MX-ald-medium",
    "marin": "es_MX-claude-high",
    "nova": "es_MX-claude-high",
}

OPENAI_TTS_VOICES = {
    "alloy", "ash", "ballad", "coral", "echo", "fable",
    "nova", "onyx", "sage", "shimmer", "verse", "cedar",
}


def resolve_voice_id(provider: str, requested_voice: str, fallback: str = "") -> str:
    candidate = (requested_voice or fallback or "").strip()
    p = (provider or "elevenlabs").strip().lower()
    if p == "elevenlabs":
        return ELEVENLABS_VOICE_ALIASES.get(candidate, candidate or ELEVENLABS_VOICE_ALIASES["es_female_warm"])
    if p == "cartesia":
        return CARTESIA_VOICE_ALIASES.get(candidate, candidate or CARTESIA_VOICE_ALIASES["cartesia_es_female"])
    if p in ("piper", "local"):
        if candidate in PIPER_VOICE_ALIASES:
            return PIPER_VOICE_ALIASES[candidate]
        if candidate.startswith("es_"):
            return candidate
        return "es_MX-claude-high"
    if candidate in OPENAI_TTS_VOICES:
        return candidate
    return "nova"


def clamp_speed(provider: str, speed: float | None) -> float:
    val = float(speed) if speed is not None else 1.0
    p = (provider or "elevenlabs").strip().lower()
    if p == "elevenlabs":
        return max(0.7, min(1.2, val))
    return max(0.5, min(1.5, val))


def _piper_models_dir() -> Path:
    env_dir = Path(os.environ.get("VOZLAB_MODELS_DIR", "/app/models")) / "piper"
    if env_dir.parent.exists():
        env_dir.mkdir(parents=True, exist_ok=True)
        return env_dir
    fallback = Path("./data/models/piper")
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _get_piper_voice(voice_name: str) -> Any:
    with _PIPER_LOCK:
        cached = _PIPER_CACHE.get(voice_name)
        if cached is not None:
            return cached

        from piper_tts import PiperVoice
        from piper_tts.download_voices import download_voice

        models_dir = _piper_models_dir()
        onnx_path = models_dir / f"{voice_name}.onnx"
        if not onnx_path.exists():
            download_voice(voice_name, models_dir)

        voice = PiperVoice.load(str(onnx_path))
        _PIPER_CACHE[voice_name] = voice
        return voice


def warmup_local_tts(voice_name: str = "es_MX-claude-high") -> None:
    """Preload Piper voice model into memory."""
    resolved = resolve_voice_id("piper", voice_name, "es_MX-claude-high")
    _get_piper_voice(resolved)


def _synthesize_piper_pcm24_chunks(text: str, voice_name: str, speed: float) -> list[bytes]:
    from piper_tts import SynthesisConfig

    voice = _get_piper_voice(voice_name)
    length_scale = round(1.0 / max(0.5, min(1.5, float(speed or 1.0))), 3)
    syn_cfg = SynthesisConfig(length_scale=length_scale)
    chunks: list[bytes] = []
    for audio_chunk in voice.synthesize(text, syn_cfg):
        pcm_bytes = audio_chunk.audio_int16_bytes
        if not pcm_bytes:
            continue
        if int(audio_chunk.sample_rate) != 24000:
            pcm_bytes = resample_pcm16(pcm_bytes, int(audio_chunk.sample_rate), 24000)
        if pcm_bytes:
            chunks.append(pcm_bytes)
    return chunks


class StreamingTtsRouter:
    """Synthesizes phrases directly into 24kHz mono PCM16 chunks."""

    def __init__(self, config: dict) -> None:
        tts_cfg = config.get("tts", {})
        llm_cfg = config.get("llm", {})
        self.provider = str(tts_cfg.get("provider", "elevenlabs")).strip().lower()
        self.model = str(tts_cfg.get("model", "eleven_flash_v2_5")).strip()
        self.default_voice = str(tts_cfg.get("default_voice", "es_female_warm")).strip()
        self.elevenlabs_api_key = str(tts_cfg.get("elevenlabs_api_key", "")).strip()
        self.cartesia_api_key = str(tts_cfg.get("cartesia_api_key", "")).strip()
        self.openai_api_key = str(llm_cfg.get("openai_api_key", "")).strip()

    def active_provider(self) -> str:
        """Select configured TTS provider or fall back cleanly."""
        if self.provider in ("piper", "local"):
            return "piper"
        if self.provider == "elevenlabs" and self.elevenlabs_api_key:
            return "elevenlabs"
        if self.provider == "cartesia" and self.cartesia_api_key:
            return "cartesia"
        if self.openai_api_key:
            return "openai"
        return self.provider

    async def stream_pcm24k(
        self,
        *,
        text: str,
        voice: str = "",
        speed: float = 1.0,
    ) -> AsyncIterator[bytes]:
        clean_text = (text or "").strip()
        if not clean_text:
            return

        provider = self.active_provider()
        resolved_voice = resolve_voice_id(provider, voice, self.default_voice)
        clamped_speed = clamp_speed(provider, speed)

        if provider == "piper":
            async for chunk in self._stream_piper_pcm24(clean_text, resolved_voice, clamped_speed):
                yield chunk
            return

        if provider == "elevenlabs":
            if not self.elevenlabs_api_key:
                raise RuntimeError("ElevenLabs API key no configurada en /admin.")
            async for chunk in self._stream_elevenlabs_pcm24(clean_text, resolved_voice, clamped_speed):
                yield chunk
            return

        if provider == "cartesia":
            if not self.cartesia_api_key:
                raise RuntimeError("Cartesia API key no configurada en /admin.")
            async for chunk in self._stream_cartesia_pcm24(clean_text, resolved_voice, clamped_speed):
                yield chunk
            return

        if not self.openai_api_key:
            raise RuntimeError("Ninguna API Key de TTS (ElevenLabs, Cartesia u OpenAI) esta configurada en /admin.")
        async for chunk in self._stream_openai_pcm24(clean_text, resolved_voice, clamped_speed):
            yield chunk

    async def _stream_piper_pcm24(self, text: str, voice_name: str, speed: float) -> AsyncIterator[bytes]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[bytes | BaseException]] = asyncio.Queue()

        def worker() -> None:
            try:
                from piper_tts import SynthesisConfig

                voice = _get_piper_voice(voice_name)
                length_scale = round(1.0 / max(0.5, min(1.5, float(speed or 1.0))), 3)
                syn_cfg = SynthesisConfig(length_scale=length_scale)
                for audio_chunk in voice.synthesize(text, syn_cfg):
                    pcm_bytes = audio_chunk.audio_int16_bytes
                    if not pcm_bytes:
                        continue
                    if int(audio_chunk.sample_rate) != 24000:
                        pcm_bytes = resample_pcm16(pcm_bytes, int(audio_chunk.sample_rate), 24000)
                    if pcm_bytes:
                        loop.call_soon_threadsafe(queue.put_nowait, pcm_bytes)
            except BaseException as exc:
                loop.call_soon_threadsafe(queue.put_nowait, exc)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=worker, daemon=True).start()

        while True:
            item = await queue.get()
            if item is None:
                break
            if isinstance(item, BaseException):
                raise item
            yield item

    async def _stream_elevenlabs_pcm24(self, text: str, voice_id: str, speed: float) -> AsyncIterator[bytes]:
        model_id = self.model or "eleven_flash_v2_5"
        url = (
            f"wss://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream-input"
            f"?model_id={model_id}&output_format=pcm_24000"
        )
        async with websockets.connect(url, additional_headers={"xi-api-key": self.elevenlabs_api_key}) as ws:
            await ws.send(
                json.dumps(
                    {
                        "text": " ",
                        "voice_settings": {"stability": 0.45, "similarity_boost": 0.75, "speed": speed},
                    }
                )
            )
            await ws.send(json.dumps({"text": f"{text} ", "try_trigger_generation": True}))
            await ws.send(json.dumps({"text": ""}))

            async for raw in ws:
                if not isinstance(raw, str):
                    continue
                msg = json.loads(raw)
                audio_b64 = msg.get("audio")
                if audio_b64:
                    yield base64.b64decode(audio_b64)
                if msg.get("isFinal"):
                    break

    async def _stream_cartesia_pcm24(self, text: str, voice_id: str, speed: float) -> AsyncIterator[bytes]:
        payload = {
            "model_id": self.model or "sonic-2",
            "transcript": text,
            "voice": {"mode": "id", "id": voice_id},
            "language": "es",
            "output_format": {"container": "raw", "encoding": "pcm_s16le", "sample_rate": 24000},
            "speed": "normal" if abs(speed - 1.0) < 0.08 else ("fast" if speed > 1.0 else "slow"),
        }
        headers = {
            "X-API-Key": self.cartesia_api_key,
            "Cartesia-Version": "2024-11-13",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            async with client.stream("POST", "https://api.cartesia.ai/tts/bytes", headers=headers, json=payload) as resp:
                resp.raise_for_status()
                async for chunk in resp.aiter_bytes(chunk_size=4800):
                    if chunk:
                        yield chunk

    async def _stream_openai_pcm24(self, text: str, voice: str, speed: float) -> AsyncIterator[bytes]:
        client = AsyncOpenAI(api_key=self.openai_api_key)
        async with client.audio.speech.with_streaming_response.create(
            model="gpt-4o-mini-tts",
            voice=voice,
            input=text,
            speed=speed,
            response_format="pcm",
        ) as response:
            async for chunk in response.iter_bytes(chunk_size=4800):
                if chunk:
                    yield chunk

    async def synthesize_preview_wav(self, *, text: str, voice: str = "", speed: float = 1.0) -> bytes:
        chunks: list[bytes] = []
        async for chunk in self.stream_pcm24k(text=text, voice=voice, speed=speed):
            chunks.append(chunk)
        return pcm16_to_wav(b"".join(chunks), sample_rate=24000)
