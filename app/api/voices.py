"""Voice profiles, voices catalog, public docs catalog & client self-service usage endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from app.auth.api_key_auth import authenticate_api_key
from app.pipeline.tts_router import provider_for_model

router = APIRouter(tags=["catalog"])

DEFAULT_VOICES: dict[str, dict[str, Any]] = {
    "kokoro": {
        "speed_min": 0.5,
        "speed_max": 1.5,
        "default_voice": "ef_dora",
        "voices": [
            {"id": "ef_dora", "label": "Dora ES Femenina (Kokoro Local $0)"},
            {"id": "em_alex", "label": "Alex ES Masculino (Kokoro Local $0)"},
            {"id": "em_santa", "label": "Santa ES Masculino (Kokoro Local $0)"},
        ],
    },
    "piper": {
        "speed_min": 0.5,
        "speed_max": 1.5,
        "default_voice": "es_MX-claude-high",
        "voices": [
            {"id": "es_MX-claude-high", "label": "Sofia MX (Piper Local $0)"},
            {"id": "es_AR-daniela-high", "label": "Daniela AR (Piper Local $0)"},
            {"id": "es_MX-ald-medium", "label": "Aldo MX Masculino (Piper Local $0)"},
            {"id": "es_ES-davefx-medium", "label": "David ES Masculino (Piper Local $0)"},
        ],
    },
    "local": {
        "speed_min": 0.5,
        "speed_max": 1.5,
        "default_voice": "es_MX-claude-high",
        "voices": [
            {"id": "es_MX-claude-high", "label": "Sofia MX (Piper Local $0)"},
            {"id": "es_AR-daniela-high", "label": "Daniela AR (Piper Local $0)"},
            {"id": "es_MX-ald-medium", "label": "Aldo MX Masculino (Piper Local $0)"},
            {"id": "es_ES-davefx-medium", "label": "David ES Masculino (Piper Local $0)"},
        ],
    },
    "azure": {
        "speed_min": 0.5,
        "speed_max": 1.5,
        "default_voice": "es-EC-AndreaNeural",
        "voices": [
            {"id": "es-EC-AndreaNeural", "label": "Andrea Ecuador Femenina (Azure Neural)"},
            {"id": "es-EC-LuisNeural", "label": "Luis Ecuador Masculino (Azure Neural)"},
            {"id": "es-CO-SalomeNeural", "label": "Salome Colombia Femenina (Azure Neural)"},
            {"id": "es-MX-DaliaNeural", "label": "Dalia Mexico Femenina (Azure Neural)"},
            {"id": "es-ES-ElviraNeural", "label": "Elvira Espana Femenina (Azure Neural)"},
            {"id": "es-ES-AlvaroNeural", "label": "Alvaro Espana Masculino (Azure Neural)"},
        ],
    },
    "openai": {
        "speed_min": 0.5,
        "speed_max": 1.5,
        "default_voice": "coral",
        "voices": [
            {"id": "coral", "label": "Coral (OpenAI TTS)"},
            {"id": "marin", "label": "Marin (OpenAI TTS)"},
            {"id": "nova", "label": "Nova (OpenAI TTS)"},
            {"id": "sage", "label": "Sage (OpenAI TTS)"},
        ],
    },
    "elevenlabs": {
        "speed_min": 0.7,
        "speed_max": 1.2,
        "default_voice": "es_female_warm",
        "voices": [
            {"id": "es_female_warm", "label": "Sofia Latina (Calida)"},
            {"id": "es_female_pro", "label": "Valeria Profesional"},
            {"id": "es_male_neutral", "label": "Mateo Neutro"},
        ],
    },
    "cartesia": {
        "speed_min": 0.5,
        "speed_max": 1.5,
        "default_voice": "cartesia_es_female",
        "voices": [
            {"id": "cartesia_es_female", "label": "Camila Natural"},
            {"id": "cartesia_es_male", "label": "Santiago Claro"},
        ],
    },
}


def _profile_to_api_item(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": p["id"],
        "name": p["id"],
        "label": f"{p['display_name']} ({p.get('tier_label') or p['tts_provider']})",
        "display_name": p["display_name"],
        "tier_label": p.get("tier_label") or "",
        "description": p.get("description") or "",
        "is_audio": True,
        "cost_tier": "economico",
        "tts_provider": p["tts_provider"],
        "default_voice": p.get("default_voice") or "",
        "speed_min": p.get("speed_min", 0.5),
        "speed_max": p.get("speed_max", 1.5),
        "call_price_per_min": p.get("current_call_price_per_min", 0.0),
        "stt_price_per_min": p.get("current_stt_price_per_min", 0.0),
        "tts_price_per_1k_chars": p.get("current_tts_price_per_1k_chars", 0.0),
        "price_version": p.get("current_price_version", 1),
    }


@router.get("/api/public/catalog")
async def public_catalog(request: Request) -> dict[str, Any]:
    """Unauthenticated catalog of active voice profiles & current tariffs for /docs."""
    profiles = request.app.state.platform_store.list_profiles(only_active=True)
    return {
        "ok": True,
        "provider": "ARIANA_VOZLAB",
        "profiles": [_profile_to_api_item(p) for p in profiles],
    }


@router.get("/api/models")
async def list_models(
    request: Request,
    api_key: dict[str, Any] = Depends(authenticate_api_key),
) -> dict[str, Any]:
    """Return active VoiceLab audio profiles allowed for the caller's API Key."""
    profiles = request.app.state.platform_store.list_profiles(only_active=True)
    allowed = [str(p).strip().lower() for p in (api_key.get("allowed_profiles") or ["*"])]
    filtered = [
        _profile_to_api_item(p)
        for p in profiles
        if "*" in allowed or str(p["id"]).lower() in allowed
    ]
    return {
        "ok": True,
        "provider": "ARIANA_VOZLAB",
        "models": filtered,
    }


@router.get("/api/voices")
async def list_voices(
    request: Request,
    model: str = Query(default="", description="Optional VozLab audio profile model ID"),
    _: dict[str, Any] = Depends(authenticate_api_key),
) -> dict[str, Any]:
    """Return TTS voices and speed bounds for the requested model profile or global default."""
    cfg = request.app.state.config_store.get_all()
    forced_provider = provider_for_model(model)
    tts_provider = forced_provider or str(cfg.get("tts", {}).get("provider", "kokoro")).lower()
    catalog = DEFAULT_VOICES.get(tts_provider, DEFAULT_VOICES["kokoro"])
    default_voice = (
        catalog.get("default_voice", "ef_dora")
        if forced_provider
        else cfg.get("tts", {}).get("default_voice", catalog.get("default_voice", "ef_dora"))
    )
    return {
        "ok": True,
        "model": model or None,
        "tts_provider": tts_provider,
        "default_voice": default_voice,
        "speed_min": catalog["speed_min"],
        "speed_max": catalog["speed_max"],
        "voices": catalog["voices"],
    }


@router.get("/v1/me/usage")
async def my_usage(
    request: Request,
    api_key: dict[str, Any] = Depends(authenticate_api_key),
) -> dict[str, Any]:
    """Self-service usage & billing statement for the authenticated API Key."""
    statement = request.app.state.platform_store.billing_statement(api_key_id=api_key["id"])
    key_summary = statement["keys"][0] if statement["keys"] else api_key
    return {
        "ok": True,
        "api_key": key_summary,
        "by_profile": statement["by_profile"],
        "ledger": statement["ledger"],
    }
