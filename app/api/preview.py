"""TTS preview endpoint for /centro-calls and /admin voice testing."""

from __future__ import annotations

import base64
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.auth.admin_auth import verify_bearer_token
from app.pipeline.tts_router import StreamingTtsRouter

router = APIRouter(prefix="/api", tags=["preview"])


class TtsPreviewRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    voice: str = ""
    speed: float = Field(default=1.0, ge=0.25, le=2.0)
    model: str = ""


@router.post("/tts/preview")
async def tts_preview(
    payload: TtsPreviewRequest,
    request: Request,
    _: str = Depends(verify_bearer_token),
) -> dict:
    """Synthesize a short preview WAV returned as base64 for /centro-calls."""
    cfg = request.app.state.config_store.get_all()
    router_tts = StreamingTtsRouter(cfg, requested_model=payload.model or None)
    try:
        wav_bytes = await router_tts.synthesize_preview_wav(
            text=payload.text,
            voice=payload.voice,
            speed=payload.speed,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return {
        "ok": True,
        "provider": router_tts.active_provider(),
        "mime_type": "audio/wav",
        "audio_base64": base64.b64encode(wav_bytes).decode("ascii"),
    }
