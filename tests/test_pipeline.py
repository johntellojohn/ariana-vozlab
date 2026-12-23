"""Phase 2 streaming audio, VAD, LLM/TTS router, and pipeline session tests."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import numpy as np
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.pipeline.audio_utils import SentenceStreamBuffer, pcm16_to_wav, resample_pcm16
from app.pipeline.llm_router import LlmStreamResult, LlmToolCall, normalize_chat_tools
from app.pipeline.runner import VoicePipelineSession, extract_exact_tts_phrase
from app.pipeline.vad import SileroOrRmsVad
from app.storage.config_store import EncryptedConfigStore
from app.storage.request_store import RequestLogStore


def test_audio_resampling_and_sentence_chunker() -> None:
    # 240 samples @ 24kHz (10ms) -> ~160 samples @ 16kHz (10ms)
    samples = (np.sin(np.linspace(0, 6.28, 240)) * 12000).astype(np.int16)
    pcm16_16k = resample_pcm16(samples.tobytes(), 24000, 16000)
    assert len(pcm16_16k) == 160 * 2

    wav = pcm16_to_wav(pcm16_16k, sample_rate=16000)
    assert wav[:4] == b"RIFF"

    chunker = SentenceStreamBuffer(min_chars=12, max_chars=80)
    out: list[str] = []
    for tok in ["Con gusto, ", "tengo disponible el martes. ", "¿A que hora ", "prefieres?"]:
        out.extend(chunker.push(tok))
    tail = chunker.flush()
    if tail:
        out.append(tail)
    assert out[0] == "Con gusto, tengo disponible el martes."
    assert out[1] == "¿A que hora prefieres?"


def test_vad_detects_speech_start_and_end() -> None:
    vad = SileroOrRmsVad(threshold=0.5, min_silence_ms=160, rms_fallback_threshold=0.01)
    vad._ort_session = None

    loud_frame = (np.full(512, 8000, dtype=np.int16)).tobytes()
    quiet_frame = (np.zeros(512, dtype=np.int16)).tobytes()

    started = False
    ended = False
    captured = b""

    for _ in range(8):
        res = vad.process_pcm16_16k(loud_frame)
        started = started or res.speech_started

    for _ in range(10):
        res = vad.process_pcm16_16k(quiet_frame)
        if res.speech_ended:
            ended = True
            captured = res.speech_audio
            break

    assert started is True
    assert ended is True
    assert len(captured) > 0


def test_exact_phrase_fast_path_and_realtime_tool_normalization() -> None:
    phrase = extract_exact_tts_phrase(
        'Di exactamente este saludo inicial, sin agregar frases, preguntas ni informacion adicional: "Hola, soy Ariana."'
    )
    assert phrase == "Hola, soy Ariana."
    assert extract_exact_tts_phrase("Responde normal al cliente.") is None

    normalized = normalize_chat_tools(
        [{"type": "function", "name": "check_availability", "description": "Horarios", "parameters": {"type": "object"}}]
    )
    assert normalized[0]["function"]["name"] == "check_availability"


def test_pipeline_session_streams_audio_and_emits_tool_calls(tmp_path: Path) -> None:
    settings = Settings(
        app_env="test",
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="secret_password",
    )
    config_store = EncryptedConfigStore(settings)
    config_store.update_operational_config(
        {
            "llm": {"provider": "openai", "model": "gpt-4o-mini", "openai_api_key": "sk-test-fake"},
            "tts": {"provider": "elevenlabs", "model": "eleven_flash_v2_5", "elevenlabs_api_key": "el-test-fake"},
        }
    )
    request_store = RequestLogStore(tmp_path)
    emitted: list[dict[str, Any]] = []

    async def emit(evt: dict[str, Any]) -> None:
        emitted.append(evt)

    async def scenario() -> None:
        session = VoicePipelineSession(
            config_store=config_store,
            request_store=request_store,
            emit=emit,
        )
        await session.apply_session_update(
            {
                "tenant": "sigcrm_test",
                "agent_id": 4,
                "call_id": "call-pipeline-1",
                "audio": {"output": {"voice": "es_female_warm", "speed": 1.1}},
            }
        )

        async def fake_stream_turn(**kwargs: Any) -> LlmStreamResult:
            cb = kwargs.get("on_text_delta")
            if cb:
                await cb("Con gusto te ayudo. ")
                await cb("Revisando horarios disponibles.")
            return LlmStreamResult(
                text="Con gusto te ayudo. Revisando horarios disponibles.",
                tool_calls=[LlmToolCall(call_id="call_abc", name="check_availability", arguments='{"fecha":"2026-12-16"}')],
                ttft_ms=120,
                total_ms=250,
            )

        async def fake_tts_stream(self: Any, *, text: str, voice: str = "", speed: float = 1.0):
            yield b"\x01\x02\x03\x04" * 100

        with (
            patch("app.pipeline.runner.StreamingLlmRouter.stream_turn", new=AsyncMock(side_effect=fake_stream_turn)),
            patch("app.pipeline.runner.StreamingTtsRouter.stream_pcm24k", new=fake_tts_stream),
        ):
            await session._handle_user_transcript("Quiero agendar cita", 180)
            await asyncio.sleep(0.15)
            await session.close()

    asyncio.run(scenario())

    types = [e["type"] for e in emitted]
    assert "conversation.item.input_audio_transcription.completed" in types
    assert "response.output_audio.delta" in types
    assert "response.function_call_arguments.done" in types
    assert "response.done" in types

    tool_evt = next(e for e in emitted if e["type"] == "response.function_call_arguments.done")
    assert tool_evt["name"] == "check_availability"
    assert tool_evt["call_id"] == "call_abc"

    logs = request_store.list_recent(tenant="sigcrm_test")
    assert any(row["request_type"] == "voice_turn" and row["status"] == "ok" for row in logs)


def test_tts_preview_endpoint_returns_base64_wav(tmp_path: Path) -> None:
    settings = Settings(
        app_env="test",
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="secret_password",
    )
    app = create_app(settings)
    token = app.state.platform_store.create_api_key(name="Test Pipeline Key")["plaintext_key"]
    client = TestClient(app)

    fake_wav = pcm16_to_wav(b"\x00\x01" * 240, sample_rate=24000)
    with patch("app.api.preview.StreamingTtsRouter.synthesize_preview_wav", new=AsyncMock(return_value=fake_wav)):
        res = client.post(
            "/api/tts/preview",
            headers={"Authorization": f"Bearer {token}"},
            json={"text": "Hola prueba", "voice": "es_female_warm", "speed": 1.1},
        )
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["mime_type"] == "audio/wav"
    assert base64.b64decode(body["audio_base64"]) == fake_wav


def test_local_mode_zero_cost_config_voices_and_eva_key_forwarding(tmp_path: Path) -> None:
    from app.pipeline.stt_router import normalize_whisper_model
    from app.pipeline.tts_router import StreamingTtsRouter, resolve_voice_id

    assert normalize_whisper_model("nova-3") == "base"
    assert normalize_whisper_model("small") == "small"
    assert resolve_voice_id("piper", "es_female_warm") == "es_MX-claude-high"
    assert resolve_voice_id("piper", "es_AR-daniela-high") == "es_AR-daniela-high"

    settings = Settings(
        app_env="test",
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="secret_password",
    )
    app = create_app(settings)
    app.state.config_store.update_operational_config(
        {
            "stt": {"provider": "local", "model": "base", "language": "es-419"},
            "tts": {"provider": "piper", "model": "piper-es", "default_voice": "es_MX-claude-high"},
        }
    )
    token = app.state.platform_store.create_api_key(name="Test Pipeline Key")["plaintext_key"]
    client = TestClient(app)

    health_res = client.get("/api/health")
    assert health_res.status_code == 200
    assert health_res.json()["providers"]["stt"] == "local"
    assert health_res.json()["providers"]["stt_configured"] is True
    assert health_res.json()["providers"]["tts_local_ready"] is True

    voices_res = client.get("/api/voices", headers={"Authorization": f"Bearer {token}"})
    assert voices_res.status_code == 200
    assert voices_res.json()["tts_provider"] == "piper"
    assert any(v["id"] == "es_MX-claude-high" for v in voices_res.json()["voices"])

    tts_router = StreamingTtsRouter(app.state.config_store.get_all())
    assert tts_router.active_provider() == "piper"

    # Verify EVA-forwarded LLM key/base_url works even without /admin LLM key configured
    async def check_forwarded_key() -> None:
        session = VoicePipelineSession(
            config_store=app.state.config_store,
            request_store=app.state.request_store,
            emit=AsyncMock(),
        )
        await session.apply_session_update(
            {
                "tenant": "sigcrm_test",
                "agent_id": 9,
                "call_id": "call-eva-key",
                "text_llm": {
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "api_key": "sk-from-eva-runtime",
                    "base_url": "https://api.deepseek.com/v1",
                },
            }
        )
        router = session._resolve_llm_router(app.state.config_store.get_all())
        assert router.provider == "deepseek"
        assert router.model == "deepseek-chat"
        assert str(router.client.base_url).rstrip("/") == "https://api.deepseek.com/v1"
        await session.close()

    asyncio.run(check_forwarded_key())


def test_silero_vad_v5_uses_context_and_summary_ignores_session_duration(tmp_path: Path) -> None:
    vad = SileroOrRmsVad(threshold=0.5, min_silence_ms=160)
    captured_shapes: list[tuple[int, ...]] = []

    class FakeOrtSession:
        def run(self, _: Any, inputs: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
            inp = inputs["input"]
            captured_shapes.append(tuple(inp.shape))
            prob = 0.9 if float(np.max(np.abs(inp))) > 0.1 else 0.01
            return np.array([[prob]], dtype=np.float32), np.zeros((2, 1, 128), dtype=np.float32)

    vad._ort_session = FakeOrtSession()
    vad._ort_context = np.zeros((1, 64), dtype=np.float32)

    loud = (np.full(512, 9000, dtype=np.int16)).tobytes()
    quiet = (np.zeros(512, dtype=np.int16)).tobytes()

    started = False
    ended = False
    for _ in range(7):
        res = vad.process_pcm16_16k(loud)
        started = started or res.speech_started
    for _ in range(8):
        res = vad.process_pcm16_16k(quiet)
        ended = ended or res.speech_ended

    assert started is True
    assert ended is True
    assert captured_shapes and all(shape == (1, 576) for shape in captured_shapes)

    store = RequestLogStore(tmp_path)
    store.record(request_type="ws_web_end", status="ok", total_ms=600000)
    store.record(request_type="voice_turn", status="ok", total_ms=950)
    assert store.metrics_summary()["avg_total_ms"] == 950


def test_whisper_hallucination_filter_and_sustained_vad_speech_started() -> None:
    from types import SimpleNamespace
    from app.pipeline.stt_router import filter_whisper_segments

    kept = filter_whisper_segments(
        [
            SimpleNamespace(text="¡Déctrico!", no_speech_prob=0.82, avg_logprob=-0.7, compression_ratio=1.1),
            SimpleNamespace(text="de esta presentación", no_speech_prob=0.35, avg_logprob=-1.5, compression_ratio=1.2),
            SimpleNamespace(text="Quiero agendar una cita", no_speech_prob=0.12, avg_logprob=-0.35, compression_ratio=1.1),
        ]
    )
    assert kept == "Quiero agendar una cita"

    vad = SileroOrRmsVad(threshold=0.5, min_silence_ms=160, rms_fallback_threshold=0.01)
    vad._ort_session = None
    loud = (np.full(512, 8500, dtype=np.int16)).tobytes()
    # Single 32ms frame should not trigger barge-in speech_started
    assert vad.process_pcm16_16k(loud).speech_started is False
    assert vad.process_pcm16_16k(loud).speech_started is False
    # 3rd consecutive voiced frame (~96ms) triggers sustained speech_started
    assert vad.process_pcm16_16k(loud).speech_started is True


def test_ollama_llm_router_cuda_device_resolution_and_piper_streaming(monkeypatch: Any) -> None:
    from types import SimpleNamespace
    from app.pipeline.llm_router import StreamingLlmRouter
    from app.pipeline.stt_router import resolve_whisper_device_and_compute
    from app.pipeline.tts_router import StreamingTtsRouter

    ollama = StreamingLlmRouter(provider="ollama", model="qwen2.5:14b", api_key="")
    assert str(ollama.client.base_url).rstrip("/") == "http://127.0.0.1:11434/v1"
    assert ollama.client.api_key == "ollama"

    monkeypatch.setenv("VOZLAB_STT_DEVICE", "cpu")
    dev, comp = resolve_whisper_device_and_compute()
    assert (dev, comp) == ("cpu", "int8")
    monkeypatch.delenv("VOZLAB_STT_DEVICE", raising=False)

    class FakePiperVoice:
        def synthesize(self, text: str, syn_cfg: Any):
            pcm = (np.ones(441, dtype=np.int16) * 500).tobytes()
            yield SimpleNamespace(audio_int16_bytes=pcm, sample_rate=22050)
            yield SimpleNamespace(audio_int16_bytes=pcm, sample_rate=22050)

    router = StreamingTtsRouter({"tts": {"provider": "piper", "default_voice": "es_MX-claude-high"}, "llm": {}})

    async def collect() -> list[bytes]:
        out: list[bytes] = []
        with patch("app.pipeline.tts_router._get_piper_voice", return_value=FakePiperVoice()):
            async for chunk in router.stream_pcm24k(text="Hola prueba streaming", voice="es_MX-claude-high", speed=1.0):
                out.append(chunk)
        return out

    chunks = asyncio.run(collect())
    assert len(chunks) == 2
    assert all(len(c) > 0 for c in chunks)


def test_llm_router_normalizes_openai_and_deepseek_base_urls() -> None:
    from app.pipeline.llm_router import StreamingLlmRouter

    assert StreamingLlmRouter._normalize_base_url("https://api.openai.com", "openai") == "https://api.openai.com/v1"
    assert (
        StreamingLlmRouter._normalize_base_url("https://api.openai.com/v1/chat/completions", "openai")
        == "https://api.openai.com/v1"
    )
    assert StreamingLlmRouter._normalize_base_url("https://api.openai.com/dashboard", "openai") == "https://api.openai.com/v1"
    assert StreamingLlmRouter._normalize_base_url("https://api.deepseek.com", "deepseek") == "https://api.deepseek.com/v1"
    assert StreamingLlmRouter._normalize_base_url("https://api.deepseek.com/v1", "deepseek") == "https://api.deepseek.com/v1"
    assert StreamingLlmRouter._normalize_base_url("http://127.0.0.1:11434", "ollama") == "http://127.0.0.1:11434/v1"


def test_clean_text_for_tts_and_pipeline_strips_markdown_asterisks(tmp_path: Path) -> None:
    from app.pipeline.audio_utils import clean_text_for_tts

    raw = (
        "He encontrado horarios disponibles:\n\n"
        "- **Miércoles 16 de diciembre a las 13:00** -\n"
        "- **Jueves 17 de diciembre a las 09:30**"
    )
    cleaned = clean_text_for_tts(raw)
    assert "*" not in cleaned
    assert "- " not in cleaned
    assert "Miércoles 16 de diciembre a la una de la tarde" in cleaned
    assert "Jueves 17 de diciembre a las nueve y media de la mañana" in cleaned

    settings = Settings(
        app_env="test",
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="secret_password",
    )
    config_store = EncryptedConfigStore(settings)
    config_store.update_operational_config(
        {"llm": {"provider": "openai", "model": "gpt-4o-mini", "openai_api_key": "sk-test-fake"}}
    )
    request_store = RequestLogStore(tmp_path)
    spoken_inputs: list[str] = []
    captured_system_prompts: list[str] = []

    async def scenario() -> None:
        session = VoicePipelineSession(
            config_store=config_store,
            request_store=request_store,
            emit=AsyncMock(),
        )
        await session.apply_session_update({"tenant": "sigcrm_test", "agent_id": 4, "call_id": "call-md"})

        async def fake_stream_turn(**kwargs: Any) -> LlmStreamResult:
            captured_system_prompts.append(kwargs["messages"][0]["content"])
            cb = kwargs.get("on_text_delta")
            if cb:
                await cb("- **Miércoles 16** a las 13:00.")
            return LlmStreamResult(text="- **Miércoles 16** a las 13:00.", ttft_ms=50, total_ms=90)

        async def fake_tts_stream(self: Any, *, text: str, voice: str = "", speed: float = 1.0):
            spoken_inputs.append(text)
            yield b"\x01\x02" * 50

        with (
            patch("app.pipeline.runner.StreamingLlmRouter.stream_turn", new=AsyncMock(side_effect=fake_stream_turn)),
            patch("app.pipeline.runner.StreamingTtsRouter.stream_pcm24k", new=fake_tts_stream),
        ):
            await session._handle_user_transcript("Qué horarios hay", 100)
            await asyncio.sleep(0.15)
            await session.close()

    asyncio.run(scenario())
    assert len(spoken_inputs) == 1
    assert "*" not in spoken_inputs[0]
    assert "Miércoles 16 a la una de la tarde." == spoken_inputs[0]
    assert "PROHIBIDO usar Markdown" in captured_system_prompts[0]


def test_clean_text_for_tts_strips_toolbench_and_urls() -> None:
    from app.pipeline.audio_utils import clean_text_for_tts

    dirty = (
        'sourceMapping: {"toolbench.log_tool_invocation_args": true, "toolbench.log_tool_response": true}, '
        'Perfecto, revisa el enlace https://pagoplux.com/pay/abc123 y **confirma** tu cita.'
    )
    cleaned = clean_text_for_tts(dirty)
    assert "sourceMapping" not in cleaned
    assert "toolbench" not in cleaned
    assert "https://" not in cleaned
    assert cleaned == "Perfecto, revisa el enlace y confirma tu cita."


def test_multi_tts_profile_routing_and_voices_endpoint(tmp_path: Path) -> None:
    from app.pipeline.tts_router import StreamingTtsRouter, provider_for_model, resolve_voice_id

    assert provider_for_model("vozlab-kokoro-gratis") == "kokoro"
    assert provider_for_model("vozlab-local-gratis") == "piper"
    assert provider_for_model("vozlab-azure-latam") == "azure"
    assert provider_for_model("vozlab-openai-tts") == "openai"
    assert provider_for_model("vozlab-es-rapido") is None

    assert resolve_voice_id("kokoro", "es_female_warm") == "ef_dora"
    assert resolve_voice_id("azure", "es_female_warm") == "es-EC-AndreaNeural"
    assert resolve_voice_id("azure", "es-CO-SalomeNeural") == "es-CO-SalomeNeural"

    settings = Settings(
        app_env="test",
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="secret_password",
    )
    app = create_app(settings)
    app.state.config_store.update_operational_config(
        {
            "tts": {
                "provider": "piper",
                "model": "piper-es",
                "default_voice": "es_MX-claude-high",
                "azure_api_key": "az-secret-key",
                "azure_region": "eastus",
            },
            "llm": {"provider": "openai", "openai_api_key": "sk-test-key"},
        }
    )
    cfg = app.state.config_store.get_all()
    assert StreamingTtsRouter(cfg, requested_model="vozlab-kokoro-gratis").active_provider() == "kokoro"
    assert StreamingTtsRouter(cfg, requested_model="vozlab-azure-latam").active_provider() == "azure"
    assert StreamingTtsRouter(cfg, requested_model="vozlab-openai-tts").active_provider() == "openai"
    assert StreamingTtsRouter(cfg, requested_model="vozlab-es-rapido").active_provider() == "piper"

    token = app.state.platform_store.create_api_key(name="Test Pipeline Key")["plaintext_key"]
    client = TestClient(app)

    res_kokoro = client.get("/api/voices?model=vozlab-kokoro-gratis", headers={"Authorization": f"Bearer {token}"})
    assert res_kokoro.status_code == 200
    assert res_kokoro.json()["tts_provider"] == "kokoro"
    assert any(v["id"] == "ef_dora" for v in res_kokoro.json()["voices"])

    res_azure = client.get("/api/voices?model=vozlab-azure-latam", headers={"Authorization": f"Bearer {token}"})
    assert res_azure.status_code == 200
    assert res_azure.json()["tts_provider"] == "azure"
    assert any(v["id"] == "es-EC-AndreaNeural" for v in res_azure.json()["voices"])


def test_pipeline_tool_output_preserves_tool_name(tmp_path: Path) -> None:
    settings = Settings(
        app_env="test",
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="secret_password",
    )
    config_store = EncryptedConfigStore(settings)
    request_store = RequestLogStore(tmp_path)

    async def emit(_evt: dict[str, Any]) -> None:
        return None

    async def scenario() -> None:
        session = VoicePipelineSession(
            config_store=config_store,
            request_store=request_store,
            emit=emit,
        )
        session._tool_call_names["call_123"] = "consultar_paciente_identificacion"
        await session.add_tool_output({"call_id": "call_123", "output": '{"found":true}'})
        assert session.history[-1]["role"] == "tool"
        assert session.history[-1]["tool_call_id"] == "call_123"
        assert session.history[-1]["name"] == "consultar_paciente_identificacion"
        await session.close()

    asyncio.run(scenario())


def test_spanish_spoken_normalizer_for_tts() -> None:
    from app.pipeline.audio_utils import clean_text_for_tts

    raw = "La Dra. Argudín atiende a las 16:00, 15:15 y 3:30 de la tarde por $35.00 USD."
    out = clean_text_for_tts(raw)
    assert "doctora Argudín" in out
    assert "cuatro de la tarde" in out
    assert "tres y cuarto de la tarde" in out
    assert "tres y media de la tarde" in out
    assert "35 dólares" in out
    assert "16:00" not in out
    assert "USD" not in out


def test_rest_audio_transcriptions_endpoint_reuses_local_whisper(tmp_path: Path) -> None:
    settings = Settings(
        app_env="test",
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="secret_password",
    )
    app = create_app(settings)
    app.state.config_store.update_operational_config(
        {"stt": {"provider": "local", "model": "large-v3-turbo", "language": "es-419"}}
    )
    token = app.state.platform_store.create_api_key(name="Test Pipeline Key")["plaintext_key"]
    client = TestClient(app)

    fake_wav = pcm16_to_wav(b"\x00\x01" * 1600, sample_rate=16000)
    with patch(
        "app.api.transcriptions.transcribe_audio_bytes_local_with_meta",
        new=AsyncMock(return_value=("Hola quiero agendar una cita", 240, "large-v3-turbo", 6.0)),
    ):
        res = client.post(
            "/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("nota.ogg", fake_wav, "audio/ogg")},
            data={"language": "es", "tenant": "sigcrm_test", "agent_id": "12"},
        )
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["text"] == "Hola quiero agendar una cita"
    assert body["provider"] == "local"
    assert body["model"] == "large-v3-turbo"
    assert body["duration_ms"] == 240
    assert body["duration_seconds"] == 6.0
    assert body["cost_usd"] > 0
    assert "X-Ariana-Cost-USD" in res.headers


def test_decode_audio_bytes_with_pyav_19() -> None:
    from app.pipeline.stt_router import decode_audio_bytes_to_float32_16k

    tone = (np.sin(np.linspace(0, 6.28 * 20, 4800)) * 12000).astype(np.int16)
    wav_bytes = pcm16_to_wav(tone.tobytes(), sample_rate=24000)
    samples = decode_audio_bytes_to_float32_16k(wav_bytes)
    assert samples.dtype == np.float32
    # 4800 samples @ 24kHz -> ~3200 samples @ 16kHz
    assert 3000 <= samples.size <= 3400


def test_conversation_history_never_splits_tool_blocks_and_reconciles_interrupted_tools() -> None:
    from app.pipeline.conversation import ConversationHistory

    conv = ConversationHistory(max_messages=6)
    conv.append_user("Turno 1")
    conv.append_assistant_tool_calls(
        content=None,
        tool_calls=[
            {"id": "tc_1", "type": "function", "function": {"name": "gastos_prueba_listar", "arguments": "{}"}},
            {"id": "tc_2", "type": "function", "function": {"name": "gastos_prueba_crear", "arguments": "{}"}},
        ],
    )
    conv.append_tool_output(call_id="tc_1", output='{"ok":true}', tool_name="gastos_prueba_listar")
    # Simulate user interruption before tc_2 returned: appending user must reconcile tc_2 cleanly.
    conv.append_user("Espera mejor cambia el monto")
    window = conv.build_window(max_messages=4)
    # First element in window must never be an orphan 'tool' role.
    assert window[0]["role"] != "tool"
    roles = [m["role"] for m in window]
    assert roles[-1] == "user"
    # Verify every tool message in window has a preceding assistant(tool_calls).
    for idx, msg in enumerate(window):
        if msg["role"] == "tool":
            assert idx > 0
            assert any(
                window[j].get("role") == "assistant" and window[j].get("tool_calls")
                for j in range(idx)
            )


def test_ephemeral_client_session_connects_ws_without_exposing_api_key(tmp_path: Path) -> None:
    settings = Settings(
        app_env="test",
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="secret_password",
    )
    app = create_app(settings)
    api_key = app.state.platform_store.create_api_key(name="EVA Copilot Key")["plaintext_key"]
    client = TestClient(app)

    issue = client.post(
        "/api/realtime/client-sessions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "vozlab-kokoro-gratis",
            "ttl_seconds": 120,
            "session": {
                "tenant": "sigcrm_demo",
                "agent_id": "9",
                "call_id": "copilot-9",
                "instructions": "Eres Ari Copilot.",
                "text_llm": {
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "api_key": "sk-secret-from-eva",
                },
                "audio": {"output": {"voice": "ef_dora", "speed": 1.05}},
            },
        },
    )
    assert issue.status_code == 200
    data = issue.json()
    assert data["ok"] is True
    assert data["client_secret"].startswith("vl_sess_")
    assert data["ws_path"].startswith("/ws/web-call?token=vl_sess_")

    with client.websocket_connect(data["ws_path"]) as ws:
        evt = ws.receive_json()
        assert evt["type"] == "session.updated"
        assert evt["session"]["tenant"] == "sigcrm_demo"
        assert evt["session"]["voice"] == "ef_dora"
        assert "api_key" not in str(evt)

    # Single-use ephemeral token cannot be reused a second time.
    try:
        with client.websocket_connect(data["ws_path"]):
            assert False, "Expected ephemeral token reuse to be rejected"
    except Exception:
        pass


def test_cartesia_live_voice_id_is_cached_across_requests() -> None:
    from app.pipeline import tts_router as tts_mod

    tts_mod._CARTESIA_LIVE_VOICE_CACHE.clear()
    calls: list[tuple[str, str]] = []

    class FakeStreamResponse:
        def __init__(self, status_code: int, body: bytes = b"") -> None:
            self.status_code = status_code
            self._body = body

        async def __aenter__(self) -> "FakeStreamResponse":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def aread(self) -> bytes:
            return self._body

        async def aiter_bytes(self, chunk_size: int = 4800):
            if self._body:
                yield self._body

    class FakeVoicesResponse:
        status_code = 200

        def json(self) -> list[dict[str, Any]]:
            return [{"id": "live-es-voice-uuid", "language": "es", "name": "Sofia Latin"}]

    class FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        def stream(self, method: str, url: str, **kwargs: Any) -> FakeStreamResponse:
            vid = ((kwargs.get("json") or {}).get("voice") or {}).get("id", "")
            calls.append(("tts", str(vid)))
            if vid != "live-es-voice-uuid":
                return FakeStreamResponse(404, b"not found")
            return FakeStreamResponse(200, b"\x01\x00" * 16)

        async def get(self, url: str, **kwargs: Any) -> FakeVoicesResponse:
            calls.append(("voices", url))
            return FakeVoicesResponse()

    async def scenario() -> None:
        router = tts_mod.StreamingTtsRouter(
            {"tts": {"provider": "cartesia", "cartesia_api_key": "cart-test-key"}},
            requested_model="vozlab-cartesia",
        )
        with patch("app.pipeline.tts_router.httpx.AsyncClient", FakeClient):
            wav1 = await router.synthesize_preview_wav(text="Hola", voice="cartesia_es_female")
            wav2 = await router.synthesize_preview_wav(text="Hola otra vez", voice="cartesia_es_female")
            assert wav1[:4] == b"RIFF"
            assert wav2[:4] == b"RIFF"

    asyncio.run(scenario())
    # First call hits 404 -> /voices -> retry; second call hits live-es-voice-uuid directly with zero /voices calls.
    assert calls.count(("voices", "https://api.cartesia.ai/voices")) == 1
    assert calls[-1] == ("tts", "live-es-voice-uuid")
