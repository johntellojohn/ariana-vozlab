"""Multi-tenant API Key authentication (vl_live_...) for HTTP and WebSocket endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request, WebSocket, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.storage.platform_store import VoicePlatformStore

_bearer_scheme = HTTPBearer(auto_error=False)


def get_platform_store(request: Request) -> VoicePlatformStore:
    return request.app.state.platform_store


def authenticate_api_key(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    platform_store: VoicePlatformStore = Depends(get_platform_store),
) -> dict[str, Any]:
    """Authenticate Bearer vl_live_... API Key (legacy static token is rejected)."""
    provided = credentials.credentials.strip() if credentials else ""
    if not provided:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Falta el header Authorization: Bearer vl_live_...",
        )

    key = platform_store.find_api_key_by_token(provided)
    if key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API Key invalida o revocada. Genera una clave vl_live_... en Ariana VozLab Platform (/app).",
        )

    if key.get("status") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Tu API Key se encuentra '{key.get('status')}'.",
        )

    return key


def enforce_key_capability(
    platform_store: VoicePlatformStore,
    key: dict[str, Any],
    *,
    capability: str,
    profile_id: str | None = None,
) -> None:
    ok, reason = platform_store.check_key_allowance(
        key,
        capability=capability,
        profile_id=profile_id,
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=reason,
        )


def authenticate_websocket_api_key(
    websocket: WebSocket,
    *,
    profile_id: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Validate Bearer vl_live_... token on WebSocket handshake with capability/profile check."""
    platform_store: VoicePlatformStore = websocket.app.state.platform_store
    auth_header = websocket.headers.get("authorization", "")
    provided = ""
    if auth_header.lower().startswith("bearer "):
        provided = auth_header[7:].strip()
    elif websocket.query_params.get("token"):
        provided = websocket.query_params.get("token", "").strip()

    if not provided:
        return None, "missing_api_key"

    key = platform_store.find_api_key_by_token(provided)
    if key is None:
        return None, "invalid_api_key"

    ok, reason = platform_store.check_key_allowance(
        key,
        capability="realtime",
        profile_id=profile_id,
    )
    if not ok:
        return None, reason

    return key, ""
