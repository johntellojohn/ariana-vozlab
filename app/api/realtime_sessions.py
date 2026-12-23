"""Ephemeral Realtime client session issuance for authenticated browser copilots (EVA)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.auth.api_key_auth import authenticate_api_key, enforce_key_capability

router = APIRouter(prefix="/api/realtime", tags=["realtime-sessions"])


class ClientSessionCreateRequest(BaseModel):
    model: str = "vozlab-es-rapido"
    ttl_seconds: int = Field(default=300, ge=30, le=1800)
    session: dict[str, Any] = Field(default_factory=dict)


@router.post("/client-sessions")
async def create_realtime_client_session(
    payload: ClientSessionCreateRequest,
    request: Request,
    api_key: dict[str, Any] = Depends(authenticate_api_key),
) -> dict[str, Any]:
    """Issue a short-lived vl_sess_... token encapsulating LLM keys, tools, and voice config server-side."""
    platform_store = request.app.state.platform_store
    ephemeral_store = request.app.state.ephemeral_sessions
    profile_id = (payload.model or "").strip() or "vozlab-es-rapido"

    enforce_key_capability(
        platform_store,
        api_key,
        capability="realtime",
        profile_id=profile_id if platform_store.get_profile(profile_id) else None,
    )

    issued = ephemeral_store.create(
        api_key=api_key,
        profile_id=profile_id,
        session_config=payload.session,
        ttl_seconds=payload.ttl_seconds,
    )
    token_q = quote(issued["client_secret"], safe="")
    model_q = quote(profile_id, safe="")

    return {
        "ok": True,
        "client_secret": issued["client_secret"],
        "expires_at": issued["expires_at"],
        "ttl_seconds": issued["ttl_seconds"],
        "model": profile_id,
        "ws_path": f"/ws/web-call?token={token_q}&model={model_q}",
    }
