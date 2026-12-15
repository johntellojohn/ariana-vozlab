"""WebSocket endpoints: /ws/realtime (gateways) and /ws/web-call (admin simulator / landing)."""

from __future__ import annotations

import json
import time
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from starlette.websockets import WebSocketState

from app.auth.admin_auth import (
    SESSION_COOKIE_NAME,
    read_session_username,
    verify_websocket_bearer,
)
from app.pipeline.runner import VoicePipelineSession
from app.realtime_ws.protocol import error_event, session_updated_event

router = APIRouter(tags=["realtime-ws"])


async def _handle_realtime_ws(websocket: WebSocket, *, is_web_demo: bool) -> None:
    config_store = websocket.app.state.config_store
    request_store = websocket.app.state.request_store

    await websocket.accept()
    started_at = time.monotonic()
    requested_model = websocket.query_params.get("model", "vozlab-es-rapido")

    async def emit(event: dict) -> None:
        if websocket.client_state != WebSocketState.CONNECTED:
            return
        try:
            await websocket.send_json(event)
        except (WebSocketDisconnect, RuntimeError):
            return

    pipeline = VoicePipelineSession(
        config_store=config_store,
        request_store=request_store,
        emit=emit,
        requested_model=requested_model,
    )

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                await emit(error_event("JSON invalido en evento WebSocket", "invalid_json"))
                continue

            event_type = str(event.get("type", ""))
            if event_type == "session.update":
                session_cfg = dict(event.get("session") or {})
                if is_web_demo and not session_cfg.get("tenant"):
                    session_cfg["tenant"] = "admin_simulator"
                await pipeline.apply_session_update(session_cfg)
                await emit(session_updated_event(session_cfg))
            elif event_type == "input_audio_buffer.append":
                await pipeline.ingest_audio_base64_24k(str(event.get("audio") or ""))
            elif event_type == "conversation.item.create":
                item = dict(event.get("item") or {})
                if item.get("type") == "function_call_output":
                    await pipeline.add_tool_output(item)
            elif event_type == "response.create":
                resp_cfg = dict(event.get("response") or {})
                pipeline.start_response_task(str(resp_cfg.get("instructions") or ""))
            elif event_type == "response.cancel":
                await pipeline.cancel_active_response()
            elif event_type == "conversation.item.truncate":
                continue
            else:
                await emit(error_event(f"Evento no reconocido: {event_type}", "unsupported_event"))
    except WebSocketDisconnect:
        elapsed_ms = int((time.monotonic() - started_at) * 1000)
        request_store.record(
            request_type="ws_web_end" if is_web_demo else "ws_session_end",
            status="ok",
            tenant=pipeline.tenant,
            agent_id=pipeline.agent_id,
            call_id=pipeline.call_id,
            model=f"{pipeline.llm_provider}:{pipeline.llm_model}",
            voice=pipeline.voice,
            speed=pipeline.speed,
            total_ms=elapsed_ms,
            summary="Sesion WebSocket finalizada",
        )
    finally:
        await pipeline.close()


@router.websocket("/ws/realtime")
async def realtime_websocket(websocket: WebSocket) -> None:
    """Gateway endpoint compatible with ariana-voice and ariana-asterisk."""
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

    await _handle_realtime_ws(websocket, is_web_demo=False)


@router.websocket("/ws/web-call")
async def web_call_websocket(websocket: WebSocket) -> None:
    """Browser microphone console endpoint (authenticated via admin cookie or Bearer)."""
    config_store = websocket.app.state.config_store
    cookie_user = read_session_username(config_store, websocket.cookies.get(SESSION_COOKIE_NAME))

    if not cookie_user and not verify_websocket_bearer(websocket, config_store):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="unauthorized")
        return

    await _handle_realtime_ws(websocket, is_web_demo=True)
