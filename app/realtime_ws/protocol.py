"""Realtime WebSocket event serialization helpers."""

from __future__ import annotations

import base64
import uuid
from typing import Any


def _evt_id() -> str:
    return f"evt_{uuid.uuid4().hex[:12]}"


def session_updated_event(session_config: dict[str, Any]) -> dict[str, Any]:
    """Build a Realtime-compatible session.updated payload for gateways."""
    return {
        "type": "session.updated",
        "event_id": _evt_id(),
        "session": session_config,
    }


def input_audio_speech_started_event() -> dict[str, Any]:
    return {
        "type": "input_audio_buffer.speech_started",
        "event_id": _evt_id(),
    }


def input_audio_speech_stopped_event() -> dict[str, Any]:
    return {
        "type": "input_audio_buffer.speech_stopped",
        "event_id": _evt_id(),
    }


def input_transcription_completed_event(transcript: str) -> dict[str, Any]:
    return {
        "type": "conversation.item.input_audio_transcription.completed",
        "event_id": _evt_id(),
        "transcript": transcript,
    }


def response_created_event(response_id: str) -> dict[str, Any]:
    return {
        "type": "response.created",
        "event_id": _evt_id(),
        "response": {"id": response_id},
    }


def response_audio_delta_event(pcm24_bytes: bytes, response_id: str, item_id: str) -> dict[str, Any]:
    return {
        "type": "response.output_audio.delta",
        "event_id": _evt_id(),
        "response_id": response_id,
        "item_id": item_id,
        "delta": base64.b64encode(pcm24_bytes).decode("ascii"),
    }


def response_audio_transcript_done_event(transcript: str, response_id: str, item_id: str) -> dict[str, Any]:
    return {
        "type": "response.output_audio_transcript.done",
        "event_id": _evt_id(),
        "response_id": response_id,
        "item_id": item_id,
        "transcript": transcript,
    }


def response_audio_done_event(response_id: str, item_id: str) -> dict[str, Any]:
    return {
        "type": "response.output_audio.done",
        "event_id": _evt_id(),
        "response_id": response_id,
        "item_id": item_id,
    }


def response_done_event(response_id: str) -> dict[str, Any]:
    return {
        "type": "response.done",
        "event_id": _evt_id(),
        "response": {"id": response_id},
    }


def function_call_arguments_done_event(call_id: str, name: str, arguments: str) -> dict[str, Any]:
    return {
        "type": "response.function_call_arguments.done",
        "event_id": _evt_id(),
        "call_id": call_id,
        "name": name,
        "arguments": arguments,
    }


def error_event(message: str, code: str = "vozlab_error") -> dict[str, Any]:
    """Build a Realtime-compatible error event."""
    return {
        "type": "error",
        "event_id": _evt_id(),
        "error": {
            "type": "invalid_request_error",
            "code": code,
            "message": message,
        },
    }
