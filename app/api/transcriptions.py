"""OpenAI-compatible REST audio transcription endpoint (/v1/audio/transcriptions)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status

from app.auth.api_key_auth import authenticate_api_key, enforce_key_capability
from app.pipeline.stt_router import (
    estimate_audio_duration_seconds,
    transcribe_audio_bytes_local_with_meta,
    transcribe_audio_bytes_openai,
)

MAX_AUDIO_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB

router = APIRouter(tags=["transcriptions"])


def _resolve_billing_profile(requested_model: str, platform_store: Any) -> str:
    clean = (requested_model or "").strip().lower()
    if clean and platform_store.get_profile(clean):
        return clean
    return "vozlab-kokoro-gratis"


async def _handle_transcription(
    request: Request,
    response: Response,
    api_key: dict[str, Any],
    file: UploadFile,
    model: str,
    language: str,
    prompt: str,
    tenant: str,
    agent_id: str,
) -> dict[str, Any]:
    platform_store = request.app.state.platform_store
    billing_profile = _resolve_billing_profile(model, platform_store)
    enforce_key_capability(
        platform_store,
        api_key,
        capability="stt",
        profile_id=billing_profile if (model or "").strip().lower().startswith("vozlab-") else None,
    )

    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El archivo de audio esta vacio.",
        )
    if len(audio_bytes) > MAX_AUDIO_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="El archivo de audio supera el limite maximo de 15 MB.",
        )

    cfg = request.app.state.config_store.get_all()
    request_store = request.app.state.request_store
    stt_cfg = cfg.get("stt", {})
    stt_provider = str(stt_cfg.get("provider", "local")).strip().lower()
    lang_resolved = (language or str(stt_cfg.get("language", "es"))).strip() or "es"
    filename = (file.filename or "audio.ogg").strip() or "audio.ogg"
    client_ip = request.client.host if request.client else ""

    requested_model = (model or "").strip()
    use_openai = (
        stt_provider == "openai"
        and not requested_model.startswith("vozlab")
        and requested_model not in ("local", "faster-whisper", "whisper-local")
    )

    duration_seconds = 0.0
    try:
        if use_openai:
            openai_key = str(cfg.get("llm", {}).get("openai_api_key", "")).strip()
            if not openai_key:
                raise RuntimeError("OpenAI API Key no configurada en /app para STT.")
            openai_model = requested_model or str(stt_cfg.get("model", "gpt-4o-mini-transcribe"))
            duration_seconds = await asyncio.to_thread(estimate_audio_duration_seconds, audio_bytes)
            text, elapsed_ms = await transcribe_audio_bytes_openai(
                api_key=openai_key,
                audio_bytes=audio_bytes,
                filename=filename,
                language=lang_resolved,
                model=openai_model,
            )
            used_provider = "openai"
            used_model = openai_model
        else:
            configured_model = str(stt_cfg.get("model", "large-v3-turbo")).strip() or "large-v3-turbo"
            whisper_size = (
                requested_model
                if requested_model.lower() in ("tiny", "base", "small", "medium", "large-v3-turbo", "large-v3")
                else configured_model
            )
            text, elapsed_ms, resolved_size, duration_seconds = await transcribe_audio_bytes_local_with_meta(
                audio_bytes=audio_bytes,
                model_size=whisper_size,
                language=lang_resolved,
                prompt=prompt,
            )
            used_provider = "local"
            used_model = resolved_size
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        request_store.record(
            request_type="audio_transcription",
            status="error",
            tenant=tenant,
            agent_id=agent_id,
            model=requested_model or str(stt_cfg.get("model", "")),
            error=err[:300],
        )
        platform_store.record_usage(
            event_type="audio_transcription",
            status="error",
            api_key_id=api_key["id"],
            api_key_name=api_key["name"],
            profile_id=billing_profile,
            tts_provider=used_provider if "used_provider" in locals() else stt_provider,
            llm_model=requested_model or str(stt_cfg.get("model", "")),
            tenant=tenant,
            agent_id=agent_id,
            error=err[:300],
            client_ip=client_ip,
            billable=False,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"No se pudo transcribir el audio: {err}",
        ) from exc

    # Bill minimum 1 second if audio produced text or non-empty bytes so every real transcription is tracked.
    billable_seconds = duration_seconds if duration_seconds > 0 else (1.0 if text else 0.0)
    usage = platform_store.record_usage(
        event_type="audio_transcription",
        status="ok",
        api_key_id=api_key["id"],
        api_key_name=api_key["name"],
        profile_id=billing_profile,
        tts_provider=used_provider,
        llm_model=f"{used_provider}:{used_model}",
        tenant=tenant,
        agent_id=agent_id,
        duration_seconds=billable_seconds,
        stt_ms=elapsed_ms,
        total_ms=elapsed_ms,
        summary=text[:160] or "(audio sin habla detectada)",
        client_ip=client_ip,
        billable=True,
    )
    request_store.record(
        request_type="audio_transcription",
        status="ok",
        tenant=tenant,
        agent_id=agent_id,
        model=f"{used_provider}:{used_model}",
        stt_ms=elapsed_ms,
        total_ms=elapsed_ms,
        summary=text[:160] or "(audio sin habla detectada)",
    )

    response.headers["X-Ariana-Request-Id"] = str(usage["request_id"])
    response.headers["X-Ariana-Cost-USD"] = f"{usage['cost_usd']:.6f}"
    if usage.get("price_version_id") is not None:
        response.headers["X-Ariana-Price-Version"] = str(usage["price_version_id"])

    return {
        "ok": True,
        "text": text,
        "provider": used_provider,
        "model": used_model,
        "language": lang_resolved,
        "duration_ms": elapsed_ms,
        "duration_seconds": round(billable_seconds, 2),
        "cost_usd": usage["cost_usd"],
        "request_id": usage["request_id"],
    }


@router.post("/v1/audio/transcriptions")
async def create_transcription_v1(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    model: str = Form(default=""),
    language: str = Form(default=""),
    prompt: str = Form(default=""),
    tenant: str = Form(default=""),
    agent_id: str = Form(default=""),
    api_key: dict[str, Any] = Depends(authenticate_api_key),
) -> dict[str, Any]:
    """OpenAI-compatible speech-to-text endpoint powered by Ariana VozLab."""
    return await _handle_transcription(request, response, api_key, file, model, language, prompt, tenant, agent_id)


@router.post("/api/audio/transcriptions")
async def create_transcription_api(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    model: str = Form(default=""),
    language: str = Form(default=""),
    prompt: str = Form(default=""),
    tenant: str = Form(default=""),
    agent_id: str = Form(default=""),
    api_key: dict[str, Any] = Depends(authenticate_api_key),
) -> dict[str, Any]:
    """Alias under /api/audio/transcriptions for EVA integrations."""
    return await _handle_transcription(request, response, api_key, file, model, language, prompt, tenant, agent_id)
