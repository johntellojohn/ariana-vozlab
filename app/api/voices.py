"""Voice profiles and audio model catalog endpoints for EVA integration."""

from fastapi import APIRouter, Depends, Query, Request

from app.auth.admin_auth import verify_bearer_token
from app.pipeline.tts_router import provider_for_model

router = APIRouter(prefix="/api", tags=["catalog"])

DEFAULT_PROFILES = [
    {
        "id": "vozlab-kokoro-gratis",
        "name": "vozlab-kokoro-gratis",
        "label": "VozLab Kokoro Local $0 (Whisper + LLM EVA + Kokoro ONNX)",
        "description": "STT y TTS 100% locales ($0 en voz) con motor Kokoro-82M ONNX, mas limpio que Piper.",
        "is_audio": True,
        "cost_tier": "economico",
        "tts_provider": "kokoro",
    },
    {
        "id": "vozlab-local-gratis",
        "name": "vozlab-local-gratis",
        "label": "VozLab Piper Local $0 (Faster-Whisper + LLM EVA + Piper)",
        "description": "STT y TTS 100% locales en CPU ($0 por audio), usando solo el LLM de texto de EVA.",
        "is_audio": True,
        "cost_tier": "economico",
        "tts_provider": "piper",
    },
    {
        "id": "vozlab-openai-tts",
        "name": "vozlab-openai-tts",
        "label": "VozLab OpenAI TTS (Whisper $0 + LLM EVA + gpt-4o-mini-tts)",
        "description": "Voz natural economica (~$0.015/min) con STT local gratuito y OpenAI TTS streaming.",
        "is_audio": True,
        "cost_tier": "economico",
        "tts_provider": "openai",
    },
    {
        "id": "vozlab-azure-latam",
        "name": "vozlab-azure-latam",
        "label": "VozLab Azure Neural LATAM/EC (Whisper $0 + Azure Neural TTS)",
        "description": "Voces neuronales oficiales de Ecuador, Colombia, Mexico y Espana (~$0.015/min, 500k chars gratis/mes).",
        "is_audio": True,
        "cost_tier": "economico",
        "tts_provider": "azure",
    },
    {
        "id": "vozlab-es-rapido",
        "name": "vozlab-es-rapido",
        "label": "VozLab ES Rapido (TTS por defecto de /admin)",
        "description": "Streaming de baja latencia usando el motor TTS activo por defecto en el panel /admin.",
        "is_audio": True,
        "cost_tier": "economico",
        "tts_provider": "default",
    },
    {
        "id": "vozlab-eleven-flash",
        "name": "vozlab-eleven-flash",
        "label": "VozLab ElevenLabs Flash v2.5",
        "description": "Voz ultra natural ElevenLabs Flash v2.5 en streaming con cerebro de texto.",
        "is_audio": True,
        "cost_tier": "economico",
        "tts_provider": "elevenlabs",
    },
    {
        "id": "vozlab-cartesia",
        "name": "vozlab-cartesia",
        "label": "VozLab Cartesia Sonic",
        "description": "Sintesis Cartesia Sonic de baja latencia compatible con rango amplio de velocidad.",
        "is_audio": True,
        "cost_tier": "economico",
        "tts_provider": "cartesia",
    },
]

DEFAULT_VOICES = {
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
    model: str = Query(default="", description="Optional VozLab audio profile model ID"),
    _: str = Depends(verify_bearer_token),
) -> dict:
    """Return TTS voices and speed bounds for the requested model profile or global default."""
    cfg = request.app.state.config_store.get_all()
    forced_provider = provider_for_model(model)
    tts_provider = forced_provider or str(cfg.get("tts", {}).get("provider", "elevenlabs")).lower()
    catalog = DEFAULT_VOICES.get(tts_provider, DEFAULT_VOICES["elevenlabs"])
    default_voice = (
        catalog.get("default_voice", "es_female_warm")
        if forced_provider
        else cfg.get("tts", {}).get("default_voice", catalog.get("default_voice", "es_female_warm"))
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
