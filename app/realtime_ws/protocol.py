"""Realtime WebSocket event serialization helpers."""

from __future__ import annotations

import uuid
from typing import Any


def session_updated_event(session_config: dict[str, Any]) -> dict[str, Any]:
    """Build a Realtime-compatible session.updated payload for gateways."""
    return {
        "type": "session.updated",
        "event_id": f"evt_{uuid.uuid4().hex[:12]}",
        "session": session_config,
    }


def error_event(message: str, code: str = "vozlab_error") -> dict[str, Any]:
    """Build a Realtime-compatible error event."""
    return {
        "type": "error",
        "event_id": f"evt_{uuid.uuid4().hex[:12]}",
        "error": {
            "type": "invalid_request_error",
            "code": code,
            "message": message,
        },
    }
