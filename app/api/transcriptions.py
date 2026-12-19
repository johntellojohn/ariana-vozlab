"""OpenAI-compatible REST audio transcription endpoint (/v1/audio/transcriptions)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status

from app.auth.admin_auth import verify_bearer_token
from app.pipeline.stt_router import (
    transcribe_audio_bytes_local,
    transcribe_audio_bytes_openai,
)

MAX_AUDIO_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB

router = APIRouter(tags=["transcriptions"])


async def _handle_transcription(
    request: Request,
    file: UploadFile,
    model: str,
    language: str,
    prompt: str,
    tenant: str,
    agent_id: str,
) -> dict:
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

    requested_model = (model or "").strip()
    use_openai = (
        stt_provider == "openai"
        and not requested_model.startswith("vozlab")
        and requested_model not in ("local", "faster-whisper", "whisper-local")
    )

    try:
        if use_openai:
            openai_key = str(cfg.get("llm", {}).get("openai_api_key", "")).strip()
            if not openai_key:
                raise RuntimeError("OpenAI API Key no configurada en /admin para STT.")
            openai_model = requested_model or str(stt_cfg.get("model", "gpt-4o-mini-transcribe"))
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
            text, elapsed_ms, resolved_size = await transcribe_audio_bytes_local(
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
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"No se pudo transcribir el audio: {err}",
        ) from exc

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

    return {
        "ok": True,
        "text": text,
        "provider": used_provider,
        "model": used_model,
        "language": lang_resolved,
        "duration_ms": elapsed_ms,
    }


@router.post("/v1/audio/transcriptions")
async def create_transcription_v1(
    request: Request,
    file: UploadFile = File(...),
    model: str = Form(default=""),
    language: str = Form(default=""),
    prompt: str = Form(default=""),
    tenant: str = Form(default=""),
    agent_id: str = Form(default=""),
    _: str = Depends(verify_bearer_token),
) -> dict:
    """OpenAI-compatible speech-to-text endpoint powered by Ariana VozLab."""
    return await _handle_transcription(request, file, model, language, prompt, tenant, agent_id)


@router.post("/api/audio/transcriptions")
async def create_transcription_api(
    request: Request,
    file: UploadFile = File(...),
    model: str = Form(default=""),
    language: str = Form(default=""),
    prompt: str = Form(default=""),
    tenant: str = Form(default=""),
    agent_id: str = Form(default=""),
    _: str = Depends(verify_bearer_token),
) -> dict:
    """Alias under /api/audio/transcriptions for EVA integrations."""
    return await _handle_transcription(request, file, model, language, prompt, tenant, agent_id)
