"""Short-lived ephemeral client session tokens for browser WebSocket connections."""

from __future__ import annotations

import secrets
import threading
import time
from typing import Any

EPHEMERAL_PREFIX = "vl_sess_"


class EphemeralSessionStore:
    """Stores short-lived pre-configured Realtime sessions issued by trusted backends (EVA)."""

    def __init__(self, *, default_ttl_seconds: int = 300) -> None:
        self._default_ttl = max(30, min(1800, int(default_ttl_seconds)))
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def create(
        self,
        *,
        api_key: dict[str, Any],
        profile_id: str,
        session_config: dict[str, Any],
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        ttl = max(30, min(1800, int(ttl_seconds or self._default_ttl)))
        now = time.time()
        expires_at = now + ttl
        token = f"{EPHEMERAL_PREFIX}{secrets.token_urlsafe(32)}"

        record = {
            "token": token,
            "api_key": dict(api_key),
            "profile_id": (profile_id or "vozlab-es-rapido").strip(),
            "session_config": dict(session_config or {}),
            "created_at": now,
            "expires_at": expires_at,
        }

        with self._lock:
            self._prune_locked(now)
            self._sessions[token] = record

        return {
            "client_secret": token,
            "expires_at": int(expires_at),
            "ttl_seconds": ttl,
            "profile_id": record["profile_id"],
        }

    def consume(self, token: str) -> dict[str, Any] | None:
        clean = (token or "").strip()
        if not clean.startswith(EPHEMERAL_PREFIX):
            return None

        now = time.time()
        with self._lock:
            self._prune_locked(now)
            entry = self._sessions.pop(clean, None)
            if not entry or float(entry.get("expires_at", 0)) < now:
                return None
            return entry

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, v in self._sessions.items() if float(v.get("expires_at", 0)) < now]
        for k in expired:
            self._sessions.pop(k, None)
