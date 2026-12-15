"""Streaming Text-to-Speech router (ElevenLabs Flash, Cartesia Sonic, OpenAI TTS)."""

from __future__ import annotations

import base64
import json
from typing import AsyncIterator

import httpx
import websockets
from openai import AsyncOpenAI

from app.pipeline.audio_utils import pcm16_to_wav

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
    if candidate in OPENAI_TTS_VOICES:
        return candidate
    return "nova"


def clamp_speed(provider: str, speed: float | None) -> float:
    val = float(speed) if speed is not None else 1.0
    p = (provider or "elevenlabs").strip().lower()
    if p == "elevenlabs":
        return max(0.7, min(1.2, val))
    return max(0.5, min(1.5, val))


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
        """Select configured TTS provider or fall back to OpenAI TTS if its key exists."""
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
