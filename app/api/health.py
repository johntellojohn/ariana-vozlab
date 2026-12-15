"""Health check endpoint."""

from datetime import datetime, timezone
from fastapi import APIRouter, Request

from app import __version__

router = APIRouter(tags=["health"])


@router.get("/api/health")
async def health(request: Request) -> dict:
    """Return service readiness and basic provider configuration status."""
    cfg = request.app.state.config_store.get_all()
    started_at: datetime = request.app.state.started_at
    uptime_seconds = int((datetime.now(timezone.utc) - started_at).total_seconds())
    return {
        "ok": True,
        "service": "ariana-vozlab",
        "version": __version__,
        "uptime_seconds": max(0, uptime_seconds),
        "providers": {
            "stt": cfg.get("stt", {}).get("provider", "deepgram"),
            "stt_configured": bool(str(cfg.get("stt", {}).get("api_key", "")).strip()),
            "llm": cfg.get("llm", {}).get("provider", "openai"),
            "openai_configured": bool(str(cfg.get("llm", {}).get("openai_api_key", "")).strip()),
            "deepseek_configured": bool(str(cfg.get("llm", {}).get("deepseek_api_key", "")).strip()),
            "tts": cfg.get("tts", {}).get("provider", "elevenlabs"),
            "elevenlabs_configured": bool(str(cfg.get("tts", {}).get("elevenlabs_api_key", "")).strip()),
            "cartesia_configured": bool(str(cfg.get("tts", {}).get("cartesia_api_key", "")).strip()),
        },
    }
