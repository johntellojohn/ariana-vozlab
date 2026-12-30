"""Admin console HTML pages, JSON auth, multi-key management, versioned tariffs, billing, logs & Voice Playground."""

from __future__ import annotations

import asyncio
import base64
import csv
import io
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app import __version__
from app.api.voices import get_full_voices_catalog
from app.auth.admin_auth import (
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    create_session_token,
    get_store_from_request,
    read_session_username,
    require_admin_api,
)
from app.pipeline.stt_router import (
    estimate_audio_duration_seconds,
    transcribe_audio_bytes_local_with_meta,
    transcribe_audio_bytes_openai,
)
from app.pipeline.tts_router import StreamingTtsRouter
from app.services.gpu_monitor import read_gpu_stats
from app.storage.config_store import EncryptedConfigStore

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "web" / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(tags=["admin"])


def _public_base_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _is_secure_request(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


_SAFE_CODE_RE = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")

_SENSITIVE_TERMS_RE = re.compile(
    r"\b("
    r"kokoro-?82m|kokoro|piper|openai|gpt-?4o-?mini-?tts|gpt-?4o|azure|"
    r"cartesia|sonic|elevenlabs|eleven|flash\s*v?2\.?5|"
    r"faster-?whisper|whisper|onnxruntime|onnx|gpu|cpu|cuda|vps|"
    r"ef_dora|es_mx-claude-high|es-ec-andreaneural|cartesia_es_female|es_female_warm|coral"
    r")\b",
    re.IGNORECASE,
)

_PUBLIC_FRIENDLY_COPY: dict[str, dict[str, str]] = {
    "vozlab-local-gratis": {
        "name": "VozLab Esencial",
        "tier": "Nivel 1 · Esencial",
        "purpose": "Ideal para respuestas rápidas, demos y alto volumen con máxima eficiencia.",
    },
    "vozlab-kokoro-gratis": {
        "name": "VozLab Ágil",
        "tier": "Nivel 1 · Alto Volumen",
        "purpose": "Equilibrio ágil para asistentes continuos, automatizaciones y pruebas en vivo.",
    },
    "vozlab-es-rapido": {
        "name": "VozLab Flexible",
        "tier": "Nivel 2 · Dinámico",
        "purpose": "Perfil adaptable para atención telefónica y flujos de voz cotidianos.",
    },
    "vozlab-openai-tts": {
        "name": "VozLab Natural",
        "tier": "Nivel 2 · Producción",
        "purpose": "Ideal para conversaciones fluidas y asistentes virtuales con tono natural.",
    },
    "vozlab-azure-latam": {
        "name": "VozLab LATAM",
        "tier": "Nivel 2 · Regional",
        "purpose": "Entonación cercana y clara pensada para atención al cliente en Latinoamérica.",
    },
    "vozlab-cartesia": {
        "name": "VozLab Turbo",
        "tier": "Nivel 3 · Ultra-Baja Latencia",
        "purpose": "Diseñada para diálogos en tiempo real donde la velocidad de respuesta es clave.",
    },
    "vozlab-eleven-flash": {
        "name": "VozLab Estudio",
        "tier": "Nivel 3 · Máxima Expresividad",
        "purpose": "Expresividad superior y matices humanos para experiencias de marca exigentes.",
    },
}


def _infer_power_from_rate(call_rate: float) -> int:
    if call_rate <= 0.012:
        return 1
    if call_rate <= 0.020:
        return 2
    if call_rate <= 0.032:
        return 3
    if call_rate <= 0.045:
        return 4
    return 5


def _sanitize_public_text(text: str, fallback: str = "") -> str:
    cleaned = _SENSITIVE_TERMS_RE.sub("", str(text or ""))
    cleaned = re.sub(r"/app\s*->\s*[^.]+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\(\$0\)|\$0|100%\s*locales?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*[—·\-]+\s*$", "", cleaned)
    cleaned = re.sub(r"^\s*[—·\-+]+\s*", "", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;-·")
    cleaned = re.sub(r"\+\s*\.", ".", cleaned)
    cleaned = re.sub(r"\b(?:STT|TTS)\s*\+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;-·+")
    return cleaned if len(cleaned) >= 4 else fallback


def _build_public_showcase_profiles(request: Request) -> list[dict[str, Any]]:
    raw_profiles = request.app.state.platform_store.list_profiles(only_active=True)
    items: list[dict[str, Any]] = []
    for p in raw_profiles:
        code = str(p.get("id") or "").strip()
        if not code:
            continue
        call_rate = float(p.get("current_call_price_per_min") or 0.0)
        tts_rate_1k = float(p.get("current_tts_price_per_1k_chars") or 0.0)
        stt_rate = float(p.get("current_stt_price_per_min") or 0.0)

        raw_power = p.get("power")
        try:
            power = int(raw_power) if raw_power is not None else _infer_power_from_rate(call_rate)
        except (TypeError, ValueError):
            power = _infer_power_from_rate(call_rate)
        power = max(1, min(5, power))

        friendly = _PUBLIC_FRIENDLY_COPY.get(code.lower(), {})
        raw_name = str(p.get("display_name") or "").strip()
        sanitized_name = _sanitize_public_text(raw_name, "")
        if not sanitized_name or sanitized_name.lower() in ("vozlab", "vozlab local"):
            name = friendly.get("name") or f"VozLab Nivel {power}"
        elif friendly and _SENSITIVE_TERMS_RE.search(raw_name):
            name = friendly["name"]
        else:
            name = sanitized_name

        raw_tier = str(p.get("tier_label") or "").strip()
        if friendly and _SENSITIVE_TERMS_RE.search(raw_tier):
            tier = friendly["tier"]
        else:
            tier = _sanitize_public_text(raw_tier, friendly.get("tier") or f"Nivel {power} · Producción")

        raw_desc = str(p.get("description") or "").strip()
        if friendly and _SENSITIVE_TERMS_RE.search(raw_desc):
            purpose = friendly["purpose"]
        else:
            purpose = _sanitize_public_text(
                raw_desc,
                friendly.get("purpose") or "Perfil de voz conversacional listo para producción y llamadas en tiempo real.",
            )

        accent_raw = p.get("accent_hex")
        accent_hex = str(accent_raw).strip() if accent_raw and re.match(r"^#[0-9a-fA-F]{6}$", str(accent_raw).strip()) else None

        sample_text = f"Hola, soy {name}. {purpose}"
        items.append(
            {
                "code": code,
                "name": name,
                "tier": tier,
                "purpose": purpose,
                "power": power,
                "call_rate": round(call_rate, 6),
                "tts_rate_1k": round(tts_rate_1k, 6),
                "stt_rate": round(stt_rate, 6),
                "accent_hex": accent_hex,
                "preview_url": f"/api/public/profiles/{code}/preview",
                "sample_text": sample_text,
                "_sort": int(p.get("sort_order") or 99),
            }
        )

    items.sort(key=lambda x: (x["power"], x["call_rate"], x["_sort"], x["name"].lower()))
    for item in items:
        item.pop("_sort", None)
    return items


def _provider_readiness(cfg: dict[str, Any]) -> dict[str, Any]:
    stt_cfg = cfg.get("stt", {})
    llm_cfg = cfg.get("llm", {})
    tts_cfg = cfg.get("tts", {})
    stt_provider = str(stt_cfg.get("provider", "local")).strip().lower()
    tts_provider = str(tts_cfg.get("provider", "kokoro")).strip().lower()
    stt_local = stt_provider in ("local", "faster-whisper", "whisper")
    tts_local = tts_provider in ("piper", "local", "kokoro")
    return {
        "stt_provider": stt_provider,
        "stt_model": str(stt_cfg.get("model", "large-v3-turbo")),
        "stt_configured": stt_local or bool(str(stt_cfg.get("api_key", "")).strip()),
        "llm_provider": str(llm_cfg.get("provider", "openai")),
        "llm_model": str(llm_cfg.get("model", "gpt-4o-mini")),
        "openai_configured": bool(str(llm_cfg.get("openai_api_key", "")).strip()),
        "deepseek_configured": bool(str(llm_cfg.get("deepseek_api_key", "")).strip()),
        "tts_provider": tts_provider,
        "tts_default_voice": str(tts_cfg.get("default_voice", "ef_dora")),
        "tts_local_ready": tts_local,
        "azure_configured": bool(str(tts_cfg.get("azure_api_key", "")).strip()),
        "azure_region": str(tts_cfg.get("azure_region", "eastus")),
        "elevenlabs_configured": bool(str(tts_cfg.get("elevenlabs_api_key", "")).strip()),
        "cartesia_configured": bool(str(tts_cfg.get("cartesia_api_key", "")).strip()),
    }


# ---------------------- Pydantic Schemas ----------------------


class JsonLoginPayload(BaseModel):
    identifier: str = ""
    username: str = ""
    password: str = Field(min_length=1)


class AdminConfigUpdatePayload(BaseModel):
    integration: dict[str, Any] | None = None
    stt: dict[str, Any] | None = None
    llm: dict[str, Any] | None = None
    tts: dict[str, Any] | None = None
    latency: dict[str, Any] | None = None


class PasswordUpdatePayload(BaseModel):
    current_password: str = Field(min_length=1)
    new_username: str | None = None
    new_password: str = Field(min_length=6, max_length=128)


class ProfileMetaUpdatePayload(BaseModel):
    display_name: str | None = None
    tier_label: str | None = None
    description: str | None = None
    default_voice: str | None = None
    is_active: bool | None = None
    sort_order: int | None = None


class ProfilePriceUpdatePayload(BaseModel):
    call_price_per_min: float = Field(ge=0.0)
    stt_price_per_min: float = Field(ge=0.0)
    tts_price_per_1k_chars: float = Field(ge=0.0)
    notes: str = ""


class CreateApiKeyPayload(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    billing_mode: str = "postpaid"
    allowed_profiles: list[str] = Field(default_factory=lambda: ["*"])
    allow_realtime: bool = True
    allow_stt: bool = True
    allow_tts: bool = True
    credit_balance_usd: float = Field(default=0.0, ge=0.0)
    spending_limit_usd: float | None = None
    minutes_limit: float | None = None


class UpdateApiKeyPayload(BaseModel):
    name: str | None = None
    description: str | None = None
    status: str | None = None
    billing_mode: str | None = None
    allowed_profiles: list[str] | None = None
    allow_realtime: bool | None = None
    allow_stt: bool | None = None
    allow_tts: bool | None = None
    spending_limit_usd: float | None = None
    minutes_limit: float | None = None


class LedgerEntryPayload(BaseModel):
    entry_type: str = Field(pattern="^(credit_topup|payment|adjustment)$")
    amount_usd: float
    notes: str = ""


class PlaygroundTtsPayload(BaseModel):
    text: str = Field(min_length=1, max_length=1500)
    model: str = "vozlab-kokoro-gratis"
    voice: str = ""
    speed: float = Field(default=1.0, ge=0.5, le=1.5)


# ---------------------- HTML Page Routes ----------------------


@router.get("/", include_in_schema=False)
async def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/app", status_code=status.HTTP_302_FOUND)


@router.get("/admin", include_in_schema=False)
async def legacy_admin_redirect() -> RedirectResponse:
    return RedirectResponse(url="/app", status_code=status.HTTP_302_FOUND)


@router.get("/admin/login", include_in_schema=False)
async def legacy_login_redirect() -> RedirectResponse:
    return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)


@router.get("/api/public/profiles")
async def public_showcase_profiles(request: Request) -> dict[str, Any]:
    """Unauthenticated sanitized catalog of active voice profiles for /login showcase."""
    return {
        "public_base_url": _public_base_url(request),
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "profiles": _build_public_showcase_profiles(request),
    }


@router.get("/api/public/profiles/{code}/preview")
async def public_profile_preview_audio(code: str, request: Request):
    """Serve cached static audio preview for an active profile without exposing paid synthesis."""
    clean_code = (code or "").strip()
    if not _SAFE_CODE_RE.match(clean_code):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Perfil no encontrado.")

    profile = request.app.state.platform_store.get_profile(clean_code)
    if not profile or not profile.get("is_active", True):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Perfil no disponible.")

    previews_dir = Path(request.app.state.settings.data_dir) / "previews"
    media_map = {
        ".mp3": "audio/mpeg",
        ".ogg": "audio/ogg",
        ".wav": "audio/wav",
    }
    for ext, media_type in media_map.items():
        candidate = (previews_dir / f"{clean_code}{ext}").resolve()
        try:
            candidate.relative_to(previews_dir.resolve())
        except ValueError:
            continue
        if candidate.is_file():
            return FileResponse(
                path=str(candidate),
                media_type=media_type,
                headers={"Cache-Control": "public, max-age=3600"},
            )

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Muestra de audio no cacheada para este perfil.",
    )


@router.get("/login", response_class=HTMLResponse, include_in_schema=False)
async def login_page(
    request: Request,
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> HTMLResponse:
    username = read_session_username(store, request.cookies.get(SESSION_COOKIE_NAME))
    if username:
        return RedirectResponse(url="/app", status_code=status.HTTP_302_FOUND)  # type: ignore[return-value]
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "error": "",
            "public_base_url": _public_base_url(request),
            "version": __version__,
            "initial_profiles": _build_public_showcase_profiles(request),
        },
    )


@router.get("/app", response_class=HTMLResponse, include_in_schema=False)
async def console_page(
    request: Request,
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> HTMLResponse:
    username = read_session_username(store, request.cookies.get(SESSION_COOKIE_NAME))
    if not username:
        return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)  # type: ignore[return-value]
    return templates.TemplateResponse(
        request,
        "console.html",
        {
            "username": username,
            "host_port": request.app.state.settings.host_port,
            "public_base_url": _public_base_url(request),
            "version": __version__,
        },
    )


@router.get("/docs", response_class=HTMLResponse, include_in_schema=False)
async def developer_docs_page(
    request: Request,
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> HTMLResponse:
    username = read_session_username(store, request.cookies.get(SESSION_COOKIE_NAME))
    return templates.TemplateResponse(
        request,
        "docs.html",
        {
            "is_authenticated": bool(username),
            "public_base_url": _public_base_url(request),
            "host_port": request.app.state.settings.host_port,
            "version": __version__,
        },
    )


# ---------------------- Auth Endpoints ----------------------


@router.post("/api/admin/auth/login")
async def api_admin_login(
    request: Request,
    payload: JsonLoginPayload,
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> JSONResponse:
    user = (payload.identifier or payload.username or "").strip()
    if not user or not store.verify_admin_login(user, payload.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario o contraseña incorrectos.",
        )
    session_token = create_session_token(store, user)
    response = JSONResponse({"ok": True, "username": user})
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        samesite="lax",
        secure=_is_secure_request(request),
        max_age=SESSION_MAX_AGE_SECONDS,
    )
    return response


@router.post("/api/admin/auth/logout")
async def api_admin_logout() -> JSONResponse:
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response


@router.post("/admin/login", include_in_schema=False)
async def legacy_login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    store: EncryptedConfigStore = Depends(get_store_from_request),
):
    if not store.verify_admin_login(username, password):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "Usuario o contraseña incorrectos.", "public_base_url": _public_base_url(request), "version": __version__},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    session_token = create_session_token(store, username.strip())
    response = RedirectResponse(url="/app", status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        samesite="lax",
        secure=_is_secure_request(request),
        max_age=SESSION_MAX_AGE_SECONDS,
    )
    return response


@router.post("/admin/logout", include_in_schema=False)
async def legacy_logout_submit() -> RedirectResponse:
    response = RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response


# ---------------------- Dashboard & Telemetry ----------------------


@router.get("/api/admin/dashboard")
async def admin_dashboard_api(
    request: Request,
    days: int = Query(default=7, ge=1, le=90),
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    platform_store = request.app.state.platform_store
    cfg = request.app.state.config_store.get_all()
    metrics = platform_store.dashboard_metrics(days=days)
    gpu = await asyncio.to_thread(read_gpu_stats)
    profiles = platform_store.list_profiles(only_active=False)
    return {
        "ok": True,
        "metrics": metrics,
        "gpu": gpu,
        "providers": _provider_readiness(cfg),
        "profiles": profiles,
    }


# ---------------------- Voice Profiles & Versioned Tariffs ----------------------


@router.get("/api/admin/profiles")
async def admin_list_profiles(
    request: Request,
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    cfg = request.app.state.config_store.get_all()
    return {
        "ok": True,
        "profiles": request.app.state.platform_store.list_profiles(only_active=False),
        "voices_catalog": get_full_voices_catalog(cfg),
    }


@router.patch("/api/admin/profiles/{profile_id}")
async def admin_update_profile(
    profile_id: str,
    payload: ProfileMetaUpdatePayload,
    request: Request,
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    updated = request.app.state.platform_store.update_profile_meta(
        profile_id,
        payload.model_dump(exclude_none=True),
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Perfil de voz no encontrado.")
    return {"ok": True, "profile": updated}


@router.post("/api/admin/profiles/{profile_id}/price")
async def admin_update_profile_price(
    profile_id: str,
    payload: ProfilePriceUpdatePayload,
    request: Request,
    admin_user: str = Depends(require_admin_api),
) -> dict[str, Any]:
    updated = request.app.state.platform_store.update_profile_pricing(
        profile_id,
        call_price_per_min=payload.call_price_per_min,
        stt_price_per_min=payload.stt_price_per_min,
        tts_price_per_1k_chars=payload.tts_price_per_1k_chars,
        notes=payload.notes,
        created_by=admin_user,
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Perfil de voz no encontrado.")
    return {"ok": True, "profile": updated}


@router.get("/api/admin/profiles/{profile_id}/price-history")
async def admin_profile_price_history(
    profile_id: str,
    request: Request,
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    history = request.app.state.platform_store.list_price_history(profile_id)
    return {"ok": True, "profile_id": profile_id, "history": history}


# ---------------------- API Keys (Tokens) ----------------------


@router.get("/api/admin/keys")
async def admin_list_keys(
    request: Request,
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    stmt = request.app.state.platform_store.billing_statement()
    return {"ok": True, "keys": stmt["keys"]}


@router.post("/api/admin/keys")
async def admin_create_key(
    payload: CreateApiKeyPayload,
    request: Request,
    admin_user: str = Depends(require_admin_api),
) -> dict[str, Any]:
    created = request.app.state.platform_store.create_api_key(
        name=payload.name,
        description=payload.description,
        billing_mode=payload.billing_mode,
        allowed_profiles=payload.allowed_profiles,
        allow_realtime=payload.allow_realtime,
        allow_stt=payload.allow_stt,
        allow_tts=payload.allow_tts,
        credit_balance_usd=payload.credit_balance_usd,
        spending_limit_usd=payload.spending_limit_usd,
        minutes_limit=payload.minutes_limit,
        created_by=admin_user,
    )
    return {"ok": True, "key": created}


@router.patch("/api/admin/keys/{key_id}")
async def admin_update_key(
    key_id: int,
    payload: UpdateApiKeyPayload,
    request: Request,
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    updates = payload.model_dump(exclude_unset=True)
    updated = request.app.state.platform_store.update_api_key(key_id, updates)
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API Key no encontrada.")
    return {"ok": True, "key": updated}


@router.post("/api/admin/keys/{key_id}/ledger")
async def admin_add_ledger(
    key_id: int,
    payload: LedgerEntryPayload,
    request: Request,
    admin_user: str = Depends(require_admin_api),
) -> dict[str, Any]:
    updated = request.app.state.platform_store.add_ledger_entry(
        api_key_id=key_id,
        entry_type=payload.entry_type,
        amount_usd=payload.amount_usd,
        notes=payload.notes,
        created_by=admin_user,
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API Key no encontrada.")
    return {"ok": True, "key": updated}


# ---------------------- Billing & Audit Logs ----------------------


@router.get("/api/admin/billing/statement")
async def admin_billing_statement(
    request: Request,
    api_key_id: int | None = Query(default=None),
    agent_id: str = Query(default=""),
    profile_id: str = Query(default=""),
    event_type: str = Query(default=""),
    status_filter: str = Query(default="", alias="status"),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    statement = request.app.state.platform_store.billing_statement(
        api_key_id=api_key_id,
        agent_id=agent_id,
        profile_id=profile_id,
        event_type=event_type,
        status=status_filter,
        date_from=date_from,
        date_to=date_to,
    )
    return {"ok": True, "statement": statement}


@router.get("/api/admin/billing/export.csv")
async def admin_billing_export_csv(
    request: Request,
    api_key_id: int | None = Query(default=None),
    agent_id: str = Query(default=""),
    profile_id: str = Query(default=""),
    event_type: str = Query(default=""),
    status_filter: str = Query(default="", alias="status"),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    _: str = Depends(require_admin_api),
) -> StreamingResponse:
    logs = request.app.state.platform_store.list_usage_logs(
        limit=500,
        api_key_id=api_key_id,
        agent_id=agent_id,
        profile_id=profile_id,
        event_type=event_type,
        status=status_filter,
        date_from=date_from,
        date_to=date_to,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "created_at",
            "request_id",
            "api_key_name",
            "event_type",
            "profile_id",
            "tts_provider",
            "voice",
            "tenant",
            "duration_seconds",
            "tts_chars",
            "stt_ms",
            "llm_ms",
            "tts_ms",
            "total_ms",
            "unit_price_usd",
            "cost_usd",
            "status",
            "summary",
        ]
    )
    for r in logs:
        writer.writerow(
            [
                r.get("created_at", ""),
                r.get("request_id", ""),
                r.get("api_key_name", ""),
                r.get("event_type", ""),
                r.get("profile_id", ""),
                r.get("tts_provider", ""),
                r.get("voice", ""),
                r.get("tenant", ""),
                r.get("duration_seconds", 0),
                r.get("tts_chars", 0),
                r.get("stt_ms", 0),
                r.get("llm_ms", 0),
                r.get("tts_ms", 0),
                r.get("total_ms", 0),
                r.get("unit_price_usd", 0),
                r.get("cost_usd", 0),
                r.get("status", ""),
                r.get("summary", ""),
            ]
        )
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="ariana-vozlab-usage.csv"'},
    )


@router.get("/api/admin/logs")
async def admin_list_logs(
    request: Request,
    limit: int = Query(default=120, ge=1, le=500),
    api_key_id: int | None = Query(default=None),
    event_type: str = Query(default=""),
    status_filter: str = Query(default="", alias="status"),
    tenant: str = Query(default=""),
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    logs = request.app.state.platform_store.list_usage_logs(
        limit=limit,
        api_key_id=api_key_id,
        event_type=event_type,
        status=status_filter,
        tenant=tenant,
    )
    return {"ok": True, "logs": logs}


# ---------------------- Voice Playground (Admin Testing, Non-Billable) ----------------------


@router.post("/api/admin/playground/tts")
async def admin_playground_tts(
    payload: PlaygroundTtsPayload,
    request: Request,
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    cfg = request.app.state.config_store.get_all()
    router_tts = StreamingTtsRouter(cfg, requested_model=payload.model or None)
    started = time.monotonic()
    try:
        wav_bytes = await router_tts.synthesize_preview_wav(
            text=payload.text,
            voice=payload.voice,
            speed=payload.speed,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
    return {
        "ok": True,
        "provider": router_tts.active_provider(),
        "profile": payload.model,
        "tts_chars": len(payload.text.strip()),
        "latency_ms": elapsed_ms,
        "mime_type": "audio/wav",
        "audio_base64": base64.b64encode(wav_bytes).decode("ascii"),
    }


@router.post("/api/admin/playground/stt")
async def admin_playground_stt(
    request: Request,
    file: UploadFile = File(...),
    language: str = Form(default="es"),
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Archivo de audio vacio.")
    cfg = request.app.state.config_store.get_all()
    stt_cfg = cfg.get("stt", {})
    stt_provider = str(stt_cfg.get("provider", "local")).strip().lower()
    lang_resolved = (language or str(stt_cfg.get("language", "es"))).strip() or "es"
    try:
        if stt_provider == "openai":
            openai_key = str(cfg.get("llm", {}).get("openai_api_key", "")).strip()
            if not openai_key:
                raise RuntimeError("Falta OpenAI API Key en Configuracion.")
            duration_s = await asyncio.to_thread(estimate_audio_duration_seconds, audio_bytes)
            text, elapsed_ms = await transcribe_audio_bytes_openai(
                api_key=openai_key,
                audio_bytes=audio_bytes,
                filename=file.filename or "playground.webm",
                language=lang_resolved,
                model=str(stt_cfg.get("model", "gpt-4o-mini-transcribe")),
            )
            used_model = str(stt_cfg.get("model", "gpt-4o-mini-transcribe"))
        else:
            whisper_size = str(stt_cfg.get("model", "large-v3-turbo")).strip() or "large-v3-turbo"
            text, elapsed_ms, used_model, duration_s = await transcribe_audio_bytes_local_with_meta(
                audio_bytes=audio_bytes,
                model_size=whisper_size,
                language=lang_resolved,
                prompt="",
            )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Error al transcribir: {type(exc).__name__}: {exc}",
        ) from exc

    return {
        "ok": True,
        "text": text,
        "provider": stt_provider,
        "model": used_model,
        "duration_seconds": round(duration_s, 2),
        "latency_ms": elapsed_ms,
    }


# ---------------------- Server Configuration & Admin Password ----------------------


@router.get("/api/admin/config")
@router.get("/admin/api/config", include_in_schema=False)
async def get_admin_config(
    _: str = Depends(require_admin_api),
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> dict[str, Any]:
    safe = store.get_public_safe_config()
    # Hide legacy static token since multi-key vl_live_... replaces it completely.
    if isinstance(safe.get("integration"), dict):
        safe["integration"].pop("vozlab_api_token", None)
    return {
        "ok": True,
        "config": safe,
    }


@router.post("/api/admin/config")
@router.post("/admin/api/config", include_in_schema=False)
async def update_admin_config(
    payload: AdminConfigUpdatePayload,
    _: str = Depends(require_admin_api),
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> dict[str, Any]:
    updated = store.update_operational_config(payload.model_dump(exclude_none=True))
    if isinstance(updated.get("integration"), dict):
        updated["integration"].pop("vozlab_api_token", None)
    return {
        "ok": True,
        "message": "Configuracion guardada y cifrada correctamente.",
        "config": updated,
    }


@router.post("/api/admin/password")
@router.post("/admin/api/password", include_in_schema=False)
async def update_admin_password(
    payload: PasswordUpdatePayload,
    current_username: str = Depends(require_admin_api),
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> JSONResponse:
    if not store.verify_admin_login(current_username, payload.current_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La contraseña actual no coincide.",
        )

    store.update_admin_credentials(payload.new_username, payload.new_password)
    final_user = (payload.new_username or "").strip() or current_username
    new_cookie = create_session_token(store, final_user)
    response = JSONResponse(
        {
            "ok": True,
            "message": "Credenciales actualizadas.",
            "username": final_user,
        }
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=new_cookie,
        httponly=True,
        samesite="lax",
        max_age=SESSION_MAX_AGE_SECONDS,
    )
    return response


@router.get("/admin/api/requests", include_in_schema=False)
async def legacy_recent_requests(
    request: Request,
    limit: int = 100,
    tenant: str = "",
    status_filter: str = "",
    _: str = Depends(require_admin_api),
) -> dict[str, Any]:
    log_store = request.app.state.request_store
    return {
        "ok": True,
        "summary": log_store.metrics_summary(),
        "requests": log_store.list_recent(limit=limit, tenant=tenant, status=status_filter),
    }
