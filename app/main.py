"""FastAPI application factory for Ariana VozLab."""

from __future__ import annotations

from datetime import datetime, timezone
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.admin_api import router as admin_router
from app.api.health import router as health_router
from app.api.preview import router as preview_router
from app.api.voices import router as voices_router
from app.config import Settings, get_settings
from app.realtime_ws.server import router as realtime_ws_router
from app.storage.config_store import EncryptedConfigStore
from app.storage.request_store import RequestLogStore


def create_app(settings: Settings | None = None) -> FastAPI:
    """Instantiate FastAPI app with isolated stores for clean runtime and testing."""
    resolved_settings = settings or get_settings()
    config_store = EncryptedConfigStore(resolved_settings)
    request_store = RequestLogStore(resolved_settings.data_dir)

    app = FastAPI(
        title=resolved_settings.app_name,
        version=__version__,
        docs_url="/api/docs" if resolved_settings.app_env != "production" else None,
        redoc_url=None,
    )
    app.state.settings = resolved_settings
    app.state.config_store = config_store
    app.state.request_store = request_store
    app.state.started_at = datetime.now(timezone.utc)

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
    app.include_router(admin_router)
    app.include_router(realtime_ws_router)

    return app


app = create_app()
