"""Streaming Text-to-Speech router (Kokoro ONNX, Piper, Azure Neural, OpenAI TTS, ElevenLabs, Cartesia)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, AsyncIterator
from xml.sax.saxutils import escape as xml_escape

import httpx
import numpy as np
import websockets
from openai import AsyncOpenAI

from app.pipeline.audio_utils import pcm16_to_wav, resample_pcm16

_PIPER_CACHE: dict[str, Any] = {}
_PIPER_LOCK = threading.Lock()
_KOKORO_INSTANCE: Any = None
_KOKORO_LOCK = threading.Lock()
_CARTESIA_LIVE_VOICE_CACHE: dict[str, str] = {}
_CARTESIA_CACHE_LOCK = threading.Lock()

KOKORO_RELEASE_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
KOKORO_MODEL_FILE = "kokoro-v1.0.onnx"
KOKORO_VOICES_FILE = "voices-v1.0.bin"

MODEL_TTS_PROVIDER_MAP: dict[str, str] = {
    "vozlab-kokoro-gratis": "kokoro",
    "vozlab-local-gratis": "piper",
    "vozlab-openai-tts": "openai",
    "vozlab-azure-latam": "azure",
    "vozlab-eleven-flash": "elevenlabs",
    "vozlab-cartesia": "cartesia",
}

ELEVENLABS_VOICE_ALIASES = {
    "es_female_warm": "EXAVITQu4vr4xnSDxMaL",
    "es_female_pro": "21m00Tcm4TlvDq8ikWAM",
    "es_male_neutral": "ErXwobaYiN019PkySvjV",
    "marin": "EXAVITQu4vr4xnSDxMaL",
    "nova": "EXAVITQu4vr4xnSDxMaL",
}

CARTESIA_VOICE_ALIASES = {
    "cartesia_es_female": "5c5ad5e7-1020-476b-8b91-fdcbe9cc313c",
    "cartesia_es_male": "34dbb662-8e98-413c-a1ef-1a3407675fe7",
    "es_female_warm": "5c5ad5e7-1020-476b-8b91-fdcbe9cc313c",
    "marin": "5c5ad5e7-1020-476b-8b91-fdcbe9cc313c",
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

KOKORO_VOICE_ALIASES = {
    "ef_dora": "ef_dora",
    "em_alex": "em_alex",
    "em_santa": "em_santa",
    "kokoro_es_female": "ef_dora",
    "kokoro_es_male": "em_alex",
    "es_female_warm": "ef_dora",
    "es_female_pro": "ef_dora",
    "es_male_neutral": "em_alex",
    "marin": "ef_dora",
    "nova": "ef_dora",
}

AZURE_VOICE_ALIASES = {
    "es-EC-AndreaNeural": "es-EC-AndreaNeural",
    "es-EC-LuisNeural": "es-EC-LuisNeural",
    "es-CO-SalomeNeural": "es-CO-SalomeNeural",
    "es-MX-DaliaNeural": "es-MX-DaliaNeural",
    "es-ES-ElviraNeural": "es-ES-ElviraNeural",
    "es-ES-AlvaroNeural": "es-ES-AlvaroNeural",
    "es_female_warm": "es-EC-AndreaNeural",
    "es_female_pro": "es-CO-SalomeNeural",
    "es_male_neutral": "es-EC-LuisNeural",
    "marin": "es-EC-AndreaNeural",
    "nova": "es-EC-AndreaNeural",
}

OPENAI_TTS_VOICES = {
    "alloy", "ash", "ballad", "coral", "echo", "fable",
    "nova", "onyx", "sage", "shimmer", "verse", "cedar",
}


def provider_for_model(requested_model: str | None) -> str | None:
    """Resolve an explicit TTS provider override from the requested VozLab model profile."""
    clean = (requested_model or "").strip().lower()
    if not clean:
        return None
    return MODEL_TTS_PROVIDER_MAP.get(clean)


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
    if p == "kokoro":
        if candidate in KOKORO_VOICE_ALIASES:
            return KOKORO_VOICE_ALIASES[candidate]
        if candidate.startswith(("ef_", "em_", "af_", "am_")):
            return candidate
        return "ef_dora"
    if p == "azure":
        if candidate in AZURE_VOICE_ALIASES:
            return AZURE_VOICE_ALIASES[candidate]
        if candidate.endswith("Neural") and "-" in candidate:
            return candidate
        return "es-EC-AndreaNeural"
    if candidate in OPENAI_TTS_VOICES:
        return candidate
    return "coral"


def clamp_speed(provider: str, speed: float | None) -> float:
    val = float(speed) if speed is not None else 1.0
    p = (provider or "elevenlabs").strip().lower()
    if p == "elevenlabs":
        return max(0.7, min(1.2, val))
    return max(0.5, min(1.5, val))


def _models_root_dir() -> Path:
    env_dir = Path(os.environ.get("VOZLAB_MODELS_DIR", "/app/models"))
    if env_dir.exists():
        return env_dir
    fallback = Path("./data/models")
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _piper_models_dir() -> Path:
    target = _models_root_dir() / "piper"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _kokoro_models_dir() -> Path:
    target = _models_root_dir() / "kokoro"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _download_file_atomic(url: str, destination: Path) -> None:
    tmp_path = destination.with_suffix(destination.suffix + ".part")
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(300.0, connect=20.0)) as client:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            with tmp_path.open("wb") as handle:
                for chunk in response.iter_bytes(chunk_size=1024 * 256):
                    if chunk:
                        handle.write(chunk)
    os.replace(tmp_path, destination)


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


def _get_kokoro_engine() -> Any:
    global _KOKORO_INSTANCE
    with _KOKORO_LOCK:
        if _KOKORO_INSTANCE is not None:
            return _KOKORO_INSTANCE

        try:
            from kokoro_onnx import Kokoro
        except ImportError as exc:
            raise RuntimeError(
                "kokoro-onnx no esta instalado en el entorno Python de ariana-vozlab. "
                "Instala con: pip install kokoro-onnx"
            ) from exc

        models_dir = _kokoro_models_dir()
        model_path = models_dir / KOKORO_MODEL_FILE
        voices_path = models_dir / KOKORO_VOICES_FILE

        if not model_path.exists():
            _download_file_atomic(f"{KOKORO_RELEASE_BASE}/{KOKORO_MODEL_FILE}", model_path)
        if not voices_path.exists():
            _download_file_atomic(f"{KOKORO_RELEASE_BASE}/{KOKORO_VOICES_FILE}", voices_path)

        _KOKORO_INSTANCE = Kokoro(str(model_path), str(voices_path))
        return _KOKORO_INSTANCE


def warmup_local_tts(voice_name: str = "es_MX-claude-high", provider: str = "piper") -> None:
    """Preload local TTS voice engine (Piper or Kokoro) into memory."""
    p = (provider or "piper").strip().lower()
    if p == "kokoro":
        _get_kokoro_engine()
        return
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

    def __init__(self, config: dict, *, requested_model: str | None = None) -> None:
        tts_cfg = config.get("tts", {})
        llm_cfg = config.get("llm", {})
        self.requested_model = (requested_model or "").strip()
        self.forced_provider = provider_for_model(self.requested_model)
        self.provider = str(tts_cfg.get("provider", "elevenlabs")).strip().lower()
        self.model = str(tts_cfg.get("model", "eleven_flash_v2_5")).strip()
        self.default_voice = str(tts_cfg.get("default_voice", "es_female_warm")).strip()
        self.elevenlabs_api_key = str(tts_cfg.get("elevenlabs_api_key", "")).strip()
        self.cartesia_api_key = str(tts_cfg.get("cartesia_api_key", "")).strip()
        self.azure_api_key = str(tts_cfg.get("azure_api_key", "")).strip()
        self.azure_region = str(tts_cfg.get("azure_region", "eastus")).strip() or "eastus"
        self.openai_api_key = str(llm_cfg.get("openai_api_key", "")).strip()

    def active_provider(self) -> str:
        """Select TTS provider from requested model profile first, or configured default."""
        if self.forced_provider:
            return self.forced_provider
        if self.provider in ("piper", "local"):
            return "piper"
        if self.provider == "kokoro":
            return "kokoro"
        if self.provider == "azure" and self.azure_api_key:
            return "azure"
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

        if provider == "kokoro":
            async for chunk in self._stream_kokoro_pcm24(clean_text, resolved_voice, clamped_speed):
                yield chunk
            return

        if provider == "piper":
            async for chunk in self._stream_piper_pcm24(clean_text, resolved_voice, clamped_speed):
                yield chunk
            return

        if provider == "azure":
            if not self.azure_api_key:
                raise RuntimeError("Azure Speech API Key no configurada en /admin de Ariana VozLab.")
            async for chunk in self._stream_azure_pcm24(clean_text, resolved_voice, clamped_speed):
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
            raise RuntimeError("Ninguna API Key de TTS (Azure, ElevenLabs, Cartesia u OpenAI) esta configurada en /admin.")
        async for chunk in self._stream_openai_pcm24(clean_text, resolved_voice, clamped_speed):
            yield chunk

    async def _stream_kokoro_pcm24(self, text: str, voice_name: str, speed: float) -> AsyncIterator[bytes]:
        def synth() -> bytes:
            engine = _get_kokoro_engine()
            lang = "es" if voice_name.startswith(("ef_", "em_")) else "en-us"
            samples, sample_rate = engine.create(text, voice=voice_name, speed=float(speed or 1.0), lang=lang)
            if samples is None or len(samples) == 0:
                return b""
            pcm16 = np.clip(np.asarray(samples, dtype=np.float32) * 32767.0, -32768.0, 32767.0).astype(np.int16).tobytes()
            if int(sample_rate) != 24000:
                pcm16 = resample_pcm16(pcm16, int(sample_rate), 24000)
            return pcm16

        pcm_bytes = await asyncio.to_thread(synth)
        chunk_size = 4800
        for offset in range(0, len(pcm_bytes), chunk_size):
            piece = pcm_bytes[offset : offset + chunk_size]
            if piece:
                yield piece

    async def _stream_piper_pcm24(self, text: str, voice_name: str, speed: float) -> AsyncIterator[bytes]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue()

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

    async def _stream_azure_pcm24(self, text: str, voice_id: str, speed: float) -> AsyncIterator[bytes]:
        parts = voice_id.split("-")
        xml_lang = f"{parts[0]}-{parts[1]}" if len(parts) >= 2 else "es-EC"
        rate_delta = int(round((float(speed or 1.0) - 1.0) * 100))
        rate_str = f"{rate_delta:+d}%"
        ssml = (
            f"<speak version='1.0' xml:lang='{xml_lang}'>"
            f"<voice name='{xml_escape(voice_id)}'>"
            f"<prosody rate='{rate_str}'>{xml_escape(text)}</prosody>"
            f"</voice></speak>"
        )
        url = f"https://{self.azure_region}.tts.speech.microsoft.com/cognitiveservices/v1"
        headers = {
            "Ocp-Apim-Subscription-Key": self.azure_api_key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "raw-24khz-16bit-mono-pcm",
            "User-Agent": "ariana-vozlab",
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            async with client.stream("POST", url, headers=headers, content=ssml.encode("utf-8")) as resp:
                resp.raise_for_status()
                async for chunk in resp.aiter_bytes(chunk_size=4800):
                    if chunk:
                        yield chunk

    async def _stream_elevenlabs_pcm24(self, text: str, voice_id: str, speed: float) -> AsyncIterator[bytes]:
        model_id = self.model if self.model.startswith("eleven_") else "eleven_flash_v2_5"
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

    async def _resolve_live_cartesia_spanish_voice(self, client: httpx.AsyncClient, headers: dict[str, str]) -> str | None:
        resp = await client.get(
            "https://api.cartesia.ai/voices",
            params={"limit": 30, "language": "es"},
            headers=headers,
        )
        if resp.status_code != 200:
            return None
        payload = resp.json()
        raw_voices = payload if isinstance(payload, list) else (payload.get("data") if isinstance(payload, dict) else [])
        if not isinstance(raw_voices, list):
            return None
        fallback_es: str | None = None
        for item in raw_voices:
            if not isinstance(item, dict):
                continue
            vid = str(item.get("id") or "").strip()
            if not vid:
                continue
            lang = str(item.get("language") or "").strip().lower()
            desc = f"{item.get('name') or ''} {item.get('description') or ''}".lower()
            if lang.startswith("es") or lang == "":
                if fallback_es is None:
                    fallback_es = vid
                if any(k in desc for k in ("mexic", "colomb", "ecuador", "latin", "per", "argent", "chile")):
                    return vid
        return fallback_es

    async def _stream_cartesia_pcm24(self, text: str, voice_id: str, speed: float) -> AsyncIterator[bytes]:
        model_id = self.model if "sonic" in self.model.lower() else "sonic-3"
        clamped_speed = round(max(0.6, min(1.5, float(speed or 1.0))), 2)
        headers = {
            "X-API-Key": self.cartesia_api_key,
            "Authorization": f"Bearer {self.cartesia_api_key}",
            "Cartesia-Version": "2025-04-16",
            "Content-Type": "application/json",
        }

        def build_payload(vid: str) -> dict[str, Any]:
            body: dict[str, Any] = {
                "model_id": model_id,
                "transcript": text,
                "voice": {"mode": "id", "id": vid},
                "language": "es",
                "output_format": {"container": "raw", "encoding": "pcm_s16le", "sample_rate": 24000},
            }
            if abs(clamped_speed - 1.0) >= 0.05:
                body["generation_config"] = {"speed": clamped_speed}
            return body

        key_hash = hashlib.sha256(self.cartesia_api_key.encode("utf-8")).hexdigest()[:12]
        cache_key = f"{key_hash}:{voice_id}"
        with _CARTESIA_CACHE_LOCK:
            effective_voice_id = _CARTESIA_LIVE_VOICE_CACHE.get(cache_key, voice_id)

        async with httpx.AsyncClient(timeout=30.0) as client:
            async with client.stream("POST", "https://api.cartesia.ai/tts/bytes", headers=headers, json=build_payload(effective_voice_id)) as resp:
                if resp.status_code == 404:
                    live_vid = await self._resolve_live_cartesia_spanish_voice(client, headers)
                    if live_vid and live_vid != effective_voice_id:
                        with _CARTESIA_CACHE_LOCK:
                            _CARTESIA_LIVE_VOICE_CACHE[cache_key] = live_vid
                        async with client.stream("POST", "https://api.cartesia.ai/tts/bytes", headers=headers, json=build_payload(live_vid)) as retry_resp:
                            if retry_resp.status_code >= 400:
                                err_body = (await retry_resp.aread()).decode("utf-8", errors="ignore")[:300]
                                raise RuntimeError(f"Cartesia HTTP {retry_resp.status_code}: {err_body}")
                            async for chunk in retry_resp.aiter_bytes(chunk_size=4800):
                                if chunk:
                                    yield chunk
                        return
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="ignore")[:300]
                    raise RuntimeError(f"Cartesia HTTP {resp.status_code}: {err_body}")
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
