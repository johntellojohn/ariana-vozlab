"""FastAPI application factory for Ariana VozLab Platform."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.admin_api import router as admin_router
from app.api.health import router as health_router
from app.api.oauth_portal_api import router as oauth_portal_router
from app.api.preview import router as preview_router
from app.api.realtime_sessions import router as realtime_sessions_router
from app.api.transcriptions import router as transcriptions_router
from app.api.voices import router as voices_router
from app.auth.ephemeral_sessions import EphemeralSessionStore
from app.config import Settings, get_settings
from app.pipeline.stt_router import warmup_local_stt
from app.pipeline.tts_router import warmup_local_tts
from app.realtime_ws.server import router as realtime_ws_router
from app.storage.config_store import EncryptedConfigStore
from app.storage.identity_store import IdentityOAuthStore
from app.storage.platform_store import VoicePlatformStore
from app.storage.request_store import RequestLogStore

logger = logging.getLogger("uvicorn.error")


async def _warmup_models_background(config_store: EncryptedConfigStore) -> None:
    cfg = config_store.get_all()
    stt_cfg = cfg.get("stt", {})
    tts_cfg = cfg.get("tts", {})
    if str(stt_cfg.get("provider", "")).lower() in ("local", "faster-whisper", "whisper"):
        try:
            model_size = str(stt_cfg.get("model", "base"))
            await asyncio.to_thread(warmup_local_stt, model_size)
            logger.info("[vozlab:warmup] Faster-Whisper '%s' cargado en RAM", model_size)
        except Exception as exc:
            logger.warning("[vozlab:warmup] No se pudo pre-cargar Whisper: %s", exc)
    tts_provider = str(tts_cfg.get("provider", "")).lower()
    if tts_provider in ("piper", "local", "kokoro"):
        try:
            voice = str(tts_cfg.get("default_voice", "ef_dora" if tts_provider == "kokoro" else "es_MX-claude-high"))
            await asyncio.to_thread(warmup_local_tts, voice, tts_provider)
            logger.info("[vozlab:warmup] TTS local '%s' (%s) cargado en RAM", tts_provider, voice)
        except Exception as exc:
            logger.warning("[vozlab:warmup] No se pudo pre-cargar TTS local (%s): %s", tts_provider, exc)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Instantiate FastAPI app with isolated stores for clean runtime and testing."""
    resolved_settings = settings or get_settings()
    config_store = EncryptedConfigStore(resolved_settings)
    request_store = RequestLogStore(resolved_settings.data_dir)
    platform_store = VoicePlatformStore(resolved_settings.data_dir)
    identity_store = IdentityOAuthStore(
        resolved_settings.data_dir,
        eva_client_id=resolved_settings.ariana_oauth_client_id,
        eva_client_secret=resolved_settings.ariana_oauth_client_secret,
        eva_allowed_redirects=resolved_settings.ariana_oauth_allowed_redirects,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        warmup_task: asyncio.Task[None] | None = None
        if resolved_settings.app_env != "test":
            warmup_task = asyncio.create_task(_warmup_models_background(config_store))
        yield
        if warmup_task and not warmup_task.done():
            warmup_task.cancel()

    app = FastAPI(
        title=resolved_settings.app_name,
        version=__version__,
        docs_url="/swagger",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.config_store = config_store
    app.state.request_store = request_store
    app.state.platform_store = platform_store
    app.state.identity_store = identity_store
    app.state.ephemeral_sessions = EphemeralSessionStore()
    app.state.started_at = datetime.now(timezone.utc)

    static_dir = Path(__file__).resolve().parent / "web" / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    cors_raw = str(config_store.get_all().get("integration", {}).get("allowed_cors_origins", "*"))
    origins = [item.strip() for item in cors_raw.split(",") if item.strip()] or ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health_router)
    app.include_router(voices_router)
    app.include_router(preview_router)
    app.include_router(realtime_sessions_router)
    app.include_router(transcriptions_router)
    app.include_router(admin_router)
    app.include_router(oauth_portal_router)
    app.include_router(realtime_ws_router)

    return app


app = create_app()
