"""Streaming Speech-to-Text providers (Deepgram Live WS + OpenAI fallback)."""

from __future__ import annotations

import asyncio
import io
import json
import time
from typing import Awaitable, Callable, Optional
from urllib.parse import urlencode

import websockets
from openai import AsyncOpenAI

from app.pipeline.audio_utils import pcm16_to_wav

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
