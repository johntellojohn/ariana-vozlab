"""Voice profiles, voices catalog, public docs catalog & client self-service usage endpoints."""

from __future__ import annotations

import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Query, Request

from app.auth.api_key_auth import authenticate_api_key
from app.pipeline.tts_router import provider_for_model

router = APIRouter(tags=["catalog"])

_ELEVENLABS_VOICES_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}
_CARTESIA_VOICES_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}
_ELEVENLABS_CACHE_TTL_SECONDS = 60.0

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
        "default_voice": "A3X0swMbEjdAQlZ4KDyY",
        "voices": [
            {"id": "A3X0swMbEjdAQlZ4KDyY", "label": "Christopher ES Ecuador (ElevenLabs)"},
            {"id": "es_female_warm", "label": "Sofia Calida (ElevenLabs Base)"},
            {"id": "es_female_pro", "label": "Valeria Profesional (ElevenLabs Base)"},
            {"id": "es_male_neutral", "label": "Mateo Neutro (ElevenLabs Base)"},
        ],
    },
    "cartesia": {
        "speed_min": 0.6,
        "speed_max": 1.5,
        "default_voice": "cartesia_es_female",
        "voices": [
            {"id": "cartesia_es_female", "label": "Daniela Latina (Cartesia Sonic-3)"},
            {"id": "cartesia_es_male", "label": "Santiago Latino (Cartesia Sonic-3)"},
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


def _fetch_elevenlabs_account_voices(api_key: str) -> list[dict[str, str]]:
    clean_key = (api_key or "").strip()
    if not clean_key:
        return []

    now = time.monotonic()
    cached = _ELEVENLABS_VOICES_CACHE.get(clean_key)
    if cached and (now - cached[0]) < _ELEVENLABS_CACHE_TTL_SECONDS:
        return cached[1]

    try:
        with httpx.Client(timeout=6.0) as client:
            resp = client.get(
                "https://api.elevenlabs.io/v1/voices",
                headers={"xi-api-key": clean_key, "Accept": "application/json"},
            )
            if resp.status_code != 200:
                return []
            payload = resp.json()
    except Exception:
        return []

    raw_voices = payload.get("voices") if isinstance(payload, dict) else None
    if not isinstance(raw_voices, list):
        return []

    prioritized: list[tuple[int, dict[str, str]]] = []
    for item in raw_voices:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("voice_id") or "").strip()
        name = str(item.get("name") or "").strip()
        if not vid or not name:
            continue

        category = str(item.get("category") or "").strip().lower()
        labels = item.get("labels") if isinstance(item.get("labels"), dict) else {}
        accent = str(labels.get("accent") or "").strip()
        language = str(labels.get("language") or "").strip()
        desc_parts = [p for p in [accent, language] if p]
        suffix = " · ".join(desc_parts) if desc_parts else (category or "ElevenLabs")
        entry = {"id": vid, "label": f"{name} ({suffix})"}

        low_meta = f"{name} {accent} {language} {category}".lower()
        is_user_voice = category in ("cloned", "generated", "professional", "high_quality") or category != "premade"
        is_spanish = any(k in low_meta for k in ("spanish", "ecuador", "colomb", "mexic", "latin", "espa", "es"))
        priority = 0 if (is_user_voice and is_spanish) else (1 if is_user_voice else (2 if is_spanish else 3))
        prioritized.append((priority, entry))

    prioritized.sort(key=lambda pair: (pair[0], pair[1]["label"].lower()))
    result = [entry for _, entry in prioritized]
    _ELEVENLABS_VOICES_CACHE[clean_key] = (now, result)
    return result


def _fetch_cartesia_spanish_voices(api_key: str) -> list[dict[str, str]]:
    clean_key = (api_key or "").strip()
    if not clean_key:
        return []

    now = time.monotonic()
    cached = _CARTESIA_VOICES_CACHE.get(clean_key)
    if cached and (now - cached[0]) < _ELEVENLABS_CACHE_TTL_SECONDS:
        return cached[1]

    try:
        with httpx.Client(timeout=6.0) as client:
            resp = client.get(
                "https://api.cartesia.ai/voices",
                params={"limit": 50, "language": "es"},
                headers={
                    "X-API-Key": clean_key,
                    "Authorization": f"Bearer {clean_key}",
                    "Cartesia-Version": "2025-04-16",
                    "Accept": "application/json",
                },
            )
            if resp.status_code != 200:
                return []
            payload = resp.json()
    except Exception:
        return []

    raw_voices = payload if isinstance(payload, list) else (payload.get("data") if isinstance(payload, dict) else None)
    if not isinstance(raw_voices, list):
        return []

    prioritized: list[tuple[int, dict[str, str]]] = []
    for item in raw_voices:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        lang = str(item.get("language") or "").strip().lower()
        desc = str(item.get("description") or "").strip()
        if not vid or not name:
            continue
        if lang and not lang.startswith("es"):
            continue
        is_owner = bool(item.get("is_owner"))
        gender = str(item.get("gender") or "").strip().lower()
        gender_tag = "F" if gender == "feminine" else ("M" if gender == "masculine" else "")
        tag = f"Propia · ES{(' · ' + gender_tag) if gender_tag else ''}" if is_owner else f"Cartesia · ES{(' · ' + gender_tag) if gender_tag else ''}"
        entry = {"id": vid, "label": f"{name} ({tag})"}
        low = f"{name} {desc}".lower()
        is_latam = any(k in low for k in ("mexic", "colomb", "ecuador", "latin", "per", "argent", "chile"))
        priority = 0 if is_owner else (1 if is_latam else 2)
        prioritized.append((priority, entry))

    prioritized.sort(key=lambda pair: (pair[0], pair[1]["label"].lower()))
    result = [entry for _, entry in prioritized[:30]]
    _CARTESIA_VOICES_CACHE[clean_key] = (now, result)
    return result


def get_voices_for_provider(tts_provider: str, cfg: dict[str, Any]) -> dict[str, Any]:
    provider = (tts_provider or "kokoro").strip().lower()
    base = DEFAULT_VOICES.get(provider, DEFAULT_VOICES["kokoro"])
    voices = list(base["voices"])
    default_voice = str(base.get("default_voice", "ef_dora"))

    if provider == "elevenlabs":
        api_key = str((cfg.get("tts") or {}).get("elevenlabs_api_key") or "").strip()
        dynamic = _fetch_elevenlabs_account_voices(api_key)
        if dynamic:
            merged: list[dict[str, str]] = []
            seen: set[str] = set()
            for item in dynamic + voices:
                vid = item["id"]
                if vid not in seen:
                    seen.add(vid)
                    merged.append(item)
            voices = merged
    elif provider == "cartesia":
        api_key = str((cfg.get("tts") or {}).get("cartesia_api_key") or "").strip()
        dynamic = _fetch_cartesia_spanish_voices(api_key)
        if dynamic:
            merged = []
            seen = set()
            for item in dynamic + voices:
                vid = item["id"]
                if vid not in seen:
                    seen.add(vid)
                    merged.append(item)
            voices = merged
            default_voice = voices[0]["id"]

    return {
        "speed_min": base["speed_min"],
        "speed_max": base["speed_max"],
        "default_voice": default_voice,
        "voices": voices,
    }


def get_full_voices_catalog(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        provider: get_voices_for_provider(provider, cfg)
        for provider in DEFAULT_VOICES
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
    catalog = get_voices_for_provider(tts_provider, cfg)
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
