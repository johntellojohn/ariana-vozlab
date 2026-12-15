"""WebSocket endpoint /ws/realtime compatible with ariana-voice and ariana-asterisk."""

from __future__ import annotations

import json
import time
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from app.auth.admin_auth import verify_websocket_bearer
from app.realtime_ws.protocol import error_event, session_updated_event

router = APIRouter(tags=["realtime-ws"])


@router.websocket("/ws/realtime")
async def realtime_websocket(websocket: WebSocket) -> None:
    """Authenticate gateway connection, handshake session.update, and record traffic."""
    config_store = websocket.app.state.config_store
    request_store = websocket.app.state.request_store

    if not verify_websocket_bearer(websocket, config_store):
        request_store.record(
            request_type="ws_realtime",
            status="error",
            summary="Conexion WebSocket rechazada por token invalido",
            error="unauthorized",
        )
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="unauthorized")
        return

    await websocket.accept()
    started_at = time.monotonic()
    requested_model = websocket.query_params.get("model", "vozlab-es-rapido")
    session_meta = {
        "tenant": "",
        "agent_id": "",
        "call_id": "",
        "voice": config_store.get_all().get("tts", {}).get("default_voice", "es_female_warm"),
        "speed": 1.0,
        "model": requested_model,
    }

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json(error_event("JSON invalido en evento WebSocket", "invalid_json"))
                continue

            event_type = str(event.get("type", ""))
            if event_type == "session.update":
                session_cfg = dict(event.get("session") or {})
                audio_out = session_cfg.get("audio", {}).get("output", {})
                session_meta["voice"] = str(audio_out.get("voice") or session_meta["voice"])
                session_meta["speed"] = float(audio_out.get("speed") or 1.0)
                session_meta["model"] = str(session_cfg.get("model") or requested_model)
                session_meta["tenant"] = str(session_cfg.get("tenant") or "")
                session_meta["agent_id"] = str(session_cfg.get("agent_id") or "")
                session_meta["call_id"] = str(session_cfg.get("call_id") or "")

                request_store.record(
                    request_type="ws_session_start",
                    status="ok",
                    tenant=session_meta["tenant"],
                    agent_id=session_meta["agent_id"],
                    call_id=session_meta["call_id"],
                    model=session_meta["model"],
                    voice=session_meta["voice"],
                    speed=session_meta["speed"],
                    summary="Handshake session.update aceptado (Phase 1 base)",
                )
                await websocket.send_json(session_updated_event(session_cfg))
            elif event_type == "input_audio_buffer.append":
                # Phase 2 hooks Pipecat Silero VAD + STT streaming pipeline here.
                continue
            elif event_type == "response.create":
                # Phase 2 streams LLM text tokens -> TTS PCM deltas back to gateway.
                continue
            elif event_type == "response.cancel":
                continue
            else:
                await websocket.send_json(
                    error_event(f"Evento no soportado aun en Fase 1: {event_type}", "unsupported_event")
                )
    except WebSocketDisconnect:
        elapsed_ms = int((time.monotonic() - started_at) * 1000)
        request_store.record(
            request_type="ws_session_end",
            status="ok",
            tenant=session_meta["tenant"],
            agent_id=session_meta["agent_id"],
            call_id=session_meta["call_id"],
            model=session_meta["model"],
            voice=session_meta["voice"],
            speed=session_meta["speed"],
            total_ms=elapsed_ms,
            summary="Sesion WebSocket finalizada",
        )
