"""Voice profiles and audio model catalog endpoints for EVA integration."""

from fastapi import APIRouter, Depends, Request

from app.auth.admin_auth import verify_bearer_token

router = APIRouter(prefix="/api", tags=["catalog"])

DEFAULT_PROFILES = [
    {
        "id": "vozlab-es-rapido",
        "name": "vozlab-es-rapido",
        "label": "VozLab ES Rápido (Deepgram + LLM Texto + Flash TTS)",
        "description": "Streaming de baja latencia (<1s) optimizado para español latino y agendamiento.",
        "is_audio": True,
        "cost_tier": "economico",
    },
    {
        "id": "vozlab-eleven-flash",
        "name": "vozlab-eleven-flash",
        "label": "VozLab ElevenLabs Flash v2.5",
        "description": "Voz ultra natural ElevenLabs Flash v2.5 en streaming con cerebro de texto.",
        "is_audio": True,
        "cost_tier": "economico",
    },
    {
        "id": "vozlab-cartesia",
        "name": "vozlab-cartesia",
        "label": "VozLab Cartesia Sonic",
        "description": "Síntesis Cartesia Sonic de baja latencia compatible con rango amplio de velocidad.",
        "is_audio": True,
        "cost_tier": "economico",
    },
]

DEFAULT_VOICES = {
    "elevenlabs": {
        "speed_min": 0.7,
        "speed_max": 1.2,
        "voices": [
            {"id": "es_female_warm", "label": "Sofia Latina (Calida)"},
            {"id": "es_female_pro", "label": "Valeria Profesional"},
            {"id": "es_male_neutral", "label": "Mateo Neutro"},
        ],
    },
    "cartesia": {
        "speed_min": 0.5,
        "speed_max": 1.5,
        "voices": [
            {"id": "cartesia_es_female", "label": "Camila Natural"},
            {"id": "cartesia_es_male", "label": "Santiago Claro"},
        ],
    },
}


@router.get("/models")
async def list_models(
    _: str = Depends(verify_bearer_token),
) -> dict:
    """Return VoiceLab audio model profiles to register/sync in EVA /llm-models."""
    return {
        "ok": True,
        "provider": "ARIANA_VOZLAB",
        "models": DEFAULT_PROFILES,
    }


@router.get("/voices")
async def list_voices(
    request: Request,
    _: str = Depends(verify_bearer_token),
) -> dict:
    """Return active TTS provider voices and supported speed bounds."""
    cfg = request.app.state.config_store.get_all()
    tts_provider = str(cfg.get("tts", {}).get("provider", "elevenlabs")).lower()
    catalog = DEFAULT_VOICES.get(tts_provider, DEFAULT_VOICES["elevenlabs"])
    return {
        "ok": True,
        "tts_provider": tts_provider,
        "default_voice": cfg.get("tts", {}).get("default_voice", "es_female_warm"),
        "speed_min": catalog["speed_min"],
        "speed_max": catalog["speed_max"],
        "voices": catalog["voices"],
    }
