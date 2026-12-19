"""TTS preview (/api/tts/preview) and OpenAI-compatible speech synthesis (/v1/audio/speech)."""

from __future__ import annotations

import base64
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.auth.api_key_auth import authenticate_api_key, enforce_key_capability
from app.pipeline.tts_router import StreamingTtsRouter

router = APIRouter(tags=["tts"])


class TtsPreviewRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    voice: str = ""
    speed: float = Field(default=1.0, ge=0.25, le=2.0)
    model: str = ""
    tenant: str = ""


class OpenAiSpeechRequest(BaseModel):
    model: str = Field(default="vozlab-kokoro-gratis")
    input: str = Field(min_length=1, max_length=4096)
    voice: str = ""
    speed: float = Field(default=1.0, ge=0.25, le=2.0)
    response_format: str = "wav"


def _resolve_profile_id(requested_model: str, platform_store: Any) -> str:
    clean = (requested_model or "").strip().lower()
    if clean and platform_store.get_profile(clean):
        return clean
    return "vozlab-es-rapido"


@router.post("/api/tts/preview")
async def tts_preview(
    payload: TtsPreviewRequest,
    request: Request,
    response: Response,
    api_key: dict[str, Any] = Depends(authenticate_api_key),
) -> dict[str, Any]:
    """Synthesize a preview WAV returned as base64 for EVA /centro-calls and external apps."""
    platform_store = request.app.state.platform_store
    profile_id = _resolve_profile_id(payload.model, platform_store)
    enforce_key_capability(
        platform_store,
        api_key,
        capability="tts",
        profile_id=profile_id if payload.model.strip() else None,
    )

    cfg = request.app.state.config_store.get_all()
    router_tts = StreamingTtsRouter(cfg, requested_model=payload.model or None)
    started = time.monotonic()
    client_ip = request.client.host if request.client else ""

    try:
        wav_bytes = await router_tts.synthesize_preview_wav(
            text=payload.text,
            voice=payload.voice,
            speed=payload.speed,
        )
    except Exception as exc:
        platform_store.record_usage(
            event_type="tts_preview",
            status="error",
            api_key_id=api_key["id"],
            api_key_name=api_key["name"],
            profile_id=profile_id,
            tts_provider=router_tts.active_provider(),
            voice=payload.voice,
            tenant=payload.tenant,
            error=str(exc)[:300],
            client_ip=client_ip,
            billable=False,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
    char_count = len(payload.text.strip())
    usage = platform_store.record_usage(
        event_type="tts_preview",
        status="ok",
        api_key_id=api_key["id"],
        api_key_name=api_key["name"],
        profile_id=profile_id,
        tts_provider=router_tts.active_provider(),
        voice=payload.voice,
        tenant=payload.tenant,
        tts_chars=char_count,
        tts_ms=elapsed_ms,
        total_ms=elapsed_ms,
        summary=payload.text.strip()[:160],
        client_ip=client_ip,
        billable=True,
    )

    response.headers["X-Ariana-Request-Id"] = str(usage["request_id"])
    response.headers["X-Ariana-Cost-USD"] = f"{usage['cost_usd']:.6f}"
    if usage.get("price_version_id") is not None:
        response.headers["X-Ariana-Price-Version"] = str(usage["price_version_id"])

    return {
        "ok": True,
        "provider": router_tts.active_provider(),
        "profile": profile_id,
        "mime_type": "audio/wav",
        "tts_chars": char_count,
        "latency_ms": elapsed_ms,
        "cost_usd": usage["cost_usd"],
        "request_id": usage["request_id"],
        "audio_base64": base64.b64encode(wav_bytes).decode("ascii"),
    }


@router.post("/v1/audio/speech")
async def openai_audio_speech(
    payload: OpenAiSpeechRequest,
    request: Request,
    api_key: dict[str, Any] = Depends(authenticate_api_key),
) -> Response:
    """OpenAI-compatible speech synthesis endpoint returning raw audio/wav bytes."""
    platform_store = request.app.state.platform_store
    profile_id = _resolve_profile_id(payload.model, platform_store)
    enforce_key_capability(
        platform_store,
        api_key,
        capability="tts",
        profile_id=profile_id if payload.model.strip() else None,
    )

    cfg = request.app.state.config_store.get_all()
    router_tts = StreamingTtsRouter(cfg, requested_model=payload.model or None)
    started = time.monotonic()
    client_ip = request.client.host if request.client else ""

    try:
        wav_bytes = await router_tts.synthesize_preview_wav(
            text=payload.input,
            voice=payload.voice,
            speed=payload.speed,
        )
    except Exception as exc:
        platform_store.record_usage(
            event_type="tts_speech",
            status="error",
            api_key_id=api_key["id"],
            api_key_name=api_key["name"],
            profile_id=profile_id,
            tts_provider=router_tts.active_provider(),
            voice=payload.voice,
            error=str(exc)[:300],
            client_ip=client_ip,
            billable=False,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
    char_count = len(payload.input.strip())
    usage = platform_store.record_usage(
        event_type="tts_speech",
        status="ok",
        api_key_id=api_key["id"],
        api_key_name=api_key["name"],
        profile_id=profile_id,
        tts_provider=router_tts.active_provider(),
        voice=payload.voice,
        tts_chars=char_count,
        tts_ms=elapsed_ms,
        total_ms=elapsed_ms,
        summary=payload.input.strip()[:160],
        client_ip=client_ip,
        billable=True,
    )

    headers = {
        "X-Ariana-Request-Id": str(usage["request_id"]),
        "X-Ariana-Cost-USD": f"{usage['cost_usd']:.6f}",
    }
    if usage.get("price_version_id") is not None:
        headers["X-Ariana-Price-Version"] = str(usage["price_version_id"])

    return Response(content=wav_bytes, media_type="audio/wav", headers=headers)
