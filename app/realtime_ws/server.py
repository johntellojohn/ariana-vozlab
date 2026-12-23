"""WebSocket endpoints: /ws/realtime (gateways) and /ws/web-call (Voice Playground)."""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from starlette.websockets import WebSocketState

from app.auth.admin_auth import SESSION_COOKIE_NAME, read_session_username
from app.auth.api_key_auth import authenticate_websocket_api_key
from app.pipeline.runner import VoicePipelineSession
from app.realtime_ws.protocol import error_event, session_updated_event

router = APIRouter(tags=["realtime-ws"])


async def _handle_realtime_ws(
    websocket: WebSocket,
    *,
    is_web_demo: bool,
    api_key: dict[str, Any] | None = None,
    preloaded_session: dict[str, Any] | None = None,
) -> None:
    config_store = websocket.app.state.config_store
    request_store = websocket.app.state.request_store
    platform_store = websocket.app.state.platform_store
    client_ip = websocket.client.host if websocket.client else ""

    await websocket.accept()
    started_at = time.monotonic()
    requested_model = (websocket.query_params.get("model") or "vozlab-es-rapido").strip() or "vozlab-es-rapido"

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
        platform_store=platform_store,
        api_key=api_key,
        is_web_demo=is_web_demo,
        client_ip=client_ip,
        emit=emit,
        requested_model=requested_model,
    )

    if preloaded_session:
        await pipeline.apply_session_update(dict(preloaded_session))
        await emit(
            session_updated_event(
                {
                    "tenant": pipeline.tenant,
                    "agent_id": pipeline.agent_id,
                    "call_id": pipeline.call_id,
                    "voice": pipeline.voice,
                    "speed": pipeline.speed,
                    "model": requested_model,
                }
            )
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
                    session_cfg["tenant"] = "admin_playground"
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
        pass
    finally:
        elapsed_s = max(0.0, time.monotonic() - started_at)
        elapsed_ms = int(elapsed_s * 1000)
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
        # Bill realtime call duration cleanly (minimum 1 second for real API key sessions).
        billable_call = (not is_web_demo) and (api_key is not None)
        billed_seconds = max(1.0, round(elapsed_s, 2)) if billable_call else round(elapsed_s, 2)
        platform_store.record_usage(
            event_type="web_playground_call" if is_web_demo else "realtime_call",
            status="ok",
            api_key_id=api_key["id"] if api_key else None,
            api_key_name=api_key["name"] if api_key else "playground_web",
            profile_id=requested_model,
            tts_provider=pipeline.active_tts_provider,
            voice=pipeline.voice,
            llm_model=f"{pipeline.llm_provider}:{pipeline.llm_model}",
            tenant=pipeline.tenant,
            agent_id=pipeline.agent_id,
            call_id=pipeline.call_id,
            duration_seconds=billed_seconds,
            tts_chars=pipeline.total_tts_chars,
            total_ms=elapsed_ms,
            summary=f"Llamada finalizada ({billed_seconds:.1f}s · {pipeline.total_tts_chars} chars TTS)",
            client_ip=client_ip,
            billable=billable_call,
        )
        await pipeline.close()


@router.websocket("/ws/realtime")
async def realtime_websocket(websocket: WebSocket) -> None:
    """Gateway endpoint compatible with ariana-voice and ariana-asterisk (requires vl_live_... API Key)."""
    request_store = websocket.app.state.request_store
    platform_store = websocket.app.state.platform_store
    requested_model = (websocket.query_params.get("model") or "vozlab-es-rapido").strip() or "vozlab-es-rapido"
    client_ip = websocket.client.host if websocket.client else ""

    api_key, err_reason = authenticate_websocket_api_key(websocket, profile_id=requested_model)
    if api_key is None:
        request_store.record(
            request_type="ws_realtime",
            status="error",
            summary="Conexion WebSocket rechazada",
            error=err_reason or "unauthorized",
        )
        platform_store.record_usage(
            event_type="realtime_call",
            status="error",
            profile_id=requested_model,
            summary="Conexion WebSocket rechazada",
            error=err_reason or "unauthorized",
            client_ip=client_ip,
            billable=False,
        )
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=(err_reason or "unauthorized")[:120])
        return

    await _handle_realtime_ws(websocket, is_web_demo=False, api_key=api_key)


@router.websocket("/ws/web-call")
async def web_call_websocket(websocket: WebSocket) -> None:
    """Browser Voice Playground & Ari Copilot Realtime endpoint (admin cookie, vl_sess_..., or vl_live_...)."""
    config_store = websocket.app.state.config_store
    cookie_user = read_session_username(config_store, websocket.cookies.get(SESSION_COOKIE_NAME))

    if cookie_user:
        await _handle_realtime_ws(websocket, is_web_demo=True, api_key=None)
        return

    token_param = (websocket.query_params.get("token") or "").strip()
    if token_param.startswith("vl_sess_"):
        ephemeral_entry = websocket.app.state.ephemeral_sessions.consume(token_param)
        if ephemeral_entry is None:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="ephemeral_session_expired")
            return
        await _handle_realtime_ws(
            websocket,
            is_web_demo=False,
            api_key=ephemeral_entry["api_key"],
            preloaded_session=ephemeral_entry.get("session_config") or {},
        )
        return

    requested_model = (websocket.query_params.get("model") or "vozlab-es-rapido").strip() or "vozlab-es-rapido"
    api_key, err_reason = authenticate_websocket_api_key(websocket, profile_id=requested_model)
    if api_key is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=(err_reason or "unauthorized")[:120])
        return

    await _handle_realtime_ws(websocket, is_web_demo=False, api_key=api_key)
