"""Per-call low-latency streaming orchestrator (VAD -> STT -> LLM -> TTS)."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
import uuid
from typing import Any, Awaitable, Callable, Optional

from app.pipeline.audio_utils import SentenceStreamBuffer, clean_text_for_tts, resample_pcm16
from app.pipeline.conversation import ConversationHistory
from app.pipeline.llm_router import StreamingLlmRouter
from app.pipeline.stt_router import (
    DeepgramLiveStt,
    transcribe_segment_local,
    transcribe_segment_openai,
)
from app.pipeline.tts_router import StreamingTtsRouter
from app.pipeline.vad import SileroOrRmsVad
from app.realtime_ws.protocol import (
    error_event,
    function_call_arguments_done_event,
    input_audio_speech_started_event,
    input_audio_speech_stopped_event,
    input_transcription_completed_event,
    response_audio_delta_event,
    response_audio_done_event,
    response_audio_transcript_done_event,
    response_created_event,
    response_done_event,
)
from app.storage.config_store import EncryptedConfigStore
from app.storage.platform_store import VoicePlatformStore
from app.storage.request_store import RequestLogStore

logger = logging.getLogger("uvicorn.error")

EmitFn = Callable[[dict[str, Any]], Awaitable[None]]

_EXACT_SPEAK_RE = re.compile(
    r'^Di exactamente[^:]*:\s*"([\s\S]+)"\s*$',
    re.IGNORECASE,
)

_VOICE_CALL_STYLE_HINT = (
    "REGLA DE LLAMADA TELEFÓNICA EN VIVO: Esta respuesta se escuchará por voz en tiempo real. "
    "Responde en máximo 2 frases cortas, naturales y directas. "
    "PROHIBIDO usar Markdown, asteriscos (*), negritas, guiones, viñetas ni listas largas. "
    "Expresa fechas, horarios y montos en lenguaje hablado natural y no vuelvas a pedir datos que el usuario ya entregó en esta conversación."
)


def extract_exact_tts_phrase(instructions: str) -> Optional[str]:
    """Fast-path exact greeting/transfer instructions without an unnecessary LLM call."""
    match = _EXACT_SPEAK_RE.match((instructions or "").strip())
    if not match:
        return None
    return match.group(1).strip()


class VoicePipelineSession:
    """Manages one active voice conversation over streaming STT -> LLM -> TTS."""

    def __init__(
        self,
        *,
        config_store: EncryptedConfigStore,
        request_store: RequestLogStore,
        emit: EmitFn,
        requested_model: str = "vozlab-es-rapido",
        platform_store: Optional[VoicePlatformStore] = None,
        api_key: Optional[dict[str, Any]] = None,
        is_web_demo: bool = False,
        client_ip: str = "",
    ) -> None:
        self.config_store = config_store
        self.request_store = request_store
        self.platform_store = platform_store
        self.api_key = api_key
        self.is_web_demo = is_web_demo
        self.client_ip = client_ip
        self.emit = emit
        self.requested_model = requested_model
        self.total_tts_chars = 0
        self.active_tts_provider = ""

        cfg = config_store.get_all()
        latency_cfg = cfg.get("latency", {})
        tts_cfg = cfg.get("tts", {})
        llm_cfg = cfg.get("llm", {})
        stt_cfg = cfg.get("stt", {})

        self.tenant = ""
        self.agent_id = ""
        self.call_id = ""
        self.language = str(stt_cfg.get("language", "es-419"))
        self.voice = str(tts_cfg.get("default_voice", "es_female_warm"))
        self.speed = 1.0
        self.instructions = "Eres un asistente de voz de EVA. Responde en español con frases breves, claras y naturales."
        self.tools: list[dict[str, Any]] = []

        self.llm_provider = str(llm_cfg.get("provider", "openai"))
        self.llm_model = str(llm_cfg.get("model", "gpt-4o-mini"))
        self.llm_api_key = ""
        self.llm_base_url = ""
        self.barge_in_enabled = bool(latency_cfg.get("barge_in_enabled", True))

        self.vad = SileroOrRmsVad(
            threshold=float(latency_cfg.get("vad_threshold", 0.5)),
            min_silence_ms=int(latency_cfg.get("vad_min_silence_ms", 300)),
        )
        self.stt_live: Optional[DeepgramLiveStt] = None
        self.conversation = ConversationHistory(max_messages=40, compact_tool_chars=1200)
        self._tool_call_names: dict[str, str] = {}
        self._session_started_logged = False
        self._active_response_task: Optional[asyncio.Task[None]] = None
        self._stt_queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue()
        self._stt_worker_task: Optional[asyncio.Task[None]] = None
        self._turn_lock = asyncio.Lock()
        self._closed = False
        self._is_bot_speaking = False
        self._last_stt_ms = 0
        self._last_speech_end_at: float | None = None

    @property
    def history(self) -> list[dict[str, Any]]:
        """Expose underlying message list for backwards-compatible inspection/tests."""
        return self.conversation._messages

    def _resolve_llm_router(self, cfg: dict[str, Any]) -> StreamingLlmRouter:
        llm_cfg = cfg.get("llm", {})
        provider = (self.llm_provider or str(llm_cfg.get("provider", "openai"))).strip().lower()
        model = (self.llm_model or str(llm_cfg.get("model", "gpt-4o-mini"))).strip()
        session_key = (self.llm_api_key or "").strip()
        session_base = (self.llm_base_url or "").strip() or None

        if provider == "ollama":
            ollama_base = session_base or str(llm_cfg.get("ollama_base_url", "http://127.0.0.1:11434/v1")).strip()
            return StreamingLlmRouter(
                provider="ollama",
                model=model,
                api_key=session_key or "ollama",
                base_url=ollama_base,
            )

        if provider == "deepseek":
            api_key = session_key or str(llm_cfg.get("deepseek_api_key", "")).strip()
            if not api_key:
                raise RuntimeError("DeepSeek API Key no configurada (ni en EVA ni en /admin).")
            return StreamingLlmRouter(
                provider="deepseek",
                model=model,
                api_key=api_key,
                base_url=session_base,
            )

        api_key = session_key or str(llm_cfg.get("openai_api_key", "")).strip()
        if not api_key:
            raise RuntimeError("OpenAI API Key no configurada (ni en EVA ni en /admin).")
        return StreamingLlmRouter(
            provider="openai",
            model=model,
            api_key=api_key,
            base_url=session_base,
        )

    async def apply_session_update(self, session_cfg: dict[str, Any]) -> None:
        cfg = self.config_store.get_all()
        stt_cfg = cfg.get("stt", {})
        llm_cfg = cfg.get("llm", {})
        tts_cfg = cfg.get("tts", {})

        self.tenant = str(session_cfg.get("tenant") or self.tenant)
        self.agent_id = str(session_cfg.get("agent_id") or self.agent_id)
        self.call_id = str(session_cfg.get("call_id") or self.call_id)
        if session_cfg.get("instructions"):
            self.instructions = str(session_cfg["instructions"])
        if isinstance(session_cfg.get("tools"), list):
            self.tools = list(session_cfg["tools"])

        audio_out = (session_cfg.get("audio") or {}).get("output") or {}
        if audio_out.get("voice"):
            self.voice = str(audio_out["voice"])
        elif tts_cfg.get("default_voice"):
            self.voice = str(tts_cfg["default_voice"])

        if audio_out.get("speed") is not None:
            self.speed = float(audio_out["speed"])

        audio_in = (session_cfg.get("audio") or {}).get("input") or {}
        in_transcription = audio_in.get("transcription") or {}
        if in_transcription.get("language"):
            self.language = str(in_transcription["language"])

        text_llm = session_cfg.get("text_llm") or {}
        if isinstance(text_llm, dict) and text_llm:
            if text_llm.get("provider"):
                self.llm_provider = str(text_llm["provider"]).lower()
            if text_llm.get("model"):
                self.llm_model = str(text_llm["model"])
            if text_llm.get("api_key"):
                self.llm_api_key = str(text_llm["api_key"]).strip()
            if text_llm.get("base_url"):
                self.llm_base_url = str(text_llm["base_url"]).strip()
        elif not self.llm_api_key:
            self.llm_provider = str(llm_cfg.get("provider", "openai")).lower()
            self.llm_model = str(llm_cfg.get("model", "gpt-4o-mini"))

        if session_cfg.get("barge_in_enabled") is not None:
            self.barge_in_enabled = bool(session_cfg["barge_in_enabled"])

        turn_detection = session_cfg.get("turn_detection") or {}
        vad_silence = session_cfg.get("vad_min_silence_ms") or turn_detection.get("silence_duration_ms")
        if vad_silence is not None:
            try:
                self.vad.min_silence_ms = max(180, min(1500, int(vad_silence)))
            except (TypeError, ValueError):
                pass

        await self._ensure_live_stt(stt_cfg)

        if not self._session_started_logged:
            self._session_started_logged = True
            self.request_store.record(
                request_type="ws_session_start",
                status="ok",
                tenant=self.tenant,
                agent_id=self.agent_id,
                call_id=self.call_id,
                model=f"{self.requested_model} -> {self.llm_model}",
                voice=self.voice,
                speed=self.speed,
                summary=f"Pipeline streaming listo (VAD={self.vad.engine_name}, STT={stt_cfg.get('provider', 'deepgram')})",
            )

    async def _ensure_live_stt(self, stt_cfg: dict[str, Any]) -> None:
        if self.stt_live is not None:
            return
        dg_key = str(stt_cfg.get("api_key", "")).strip()
        if str(stt_cfg.get("provider", "deepgram")).lower() == "deepgram" and dg_key:
            dg_lang = self.language if "-" in self.language else str(stt_cfg.get("language", "es-419"))
            self.stt_live = DeepgramLiveStt(
                api_key=dg_key,
                model=str(stt_cfg.get("model", "nova-3")),
                language=dg_lang,
                endpointing_ms=int(self.config_store.get_all().get("latency", {}).get("vad_min_silence_ms", 300)),
                on_speech_started=self._handle_speech_started,
                on_final_transcript=self._handle_user_transcript,
                on_error=self._handle_pipeline_error,
            )
            try:
                await self.stt_live.connect()
            except Exception as exc:
                self.stt_live = None
                await self._handle_pipeline_error(f"No se pudo conectar Deepgram live WS, usando fallback VAD+OpenAI: {exc}")

    async def ingest_audio_base64_24k(self, audio_b64: str) -> None:
        if not audio_b64 or self._closed:
            return
        pcm24 = base64.b64decode(audio_b64)
        await self.ingest_pcm24(pcm24)

    async def ingest_pcm24(self, pcm24: bytes) -> None:
        if not pcm24 or self._closed:
            return
        pcm16 = resample_pcm16(pcm24, 24000, 16000)
        if not pcm16:
            return

        vad_res = self.vad.process_pcm16_16k(pcm16)
        if vad_res.speech_started:
            await self._handle_speech_started()
        if vad_res.speech_ended:
            self._last_speech_end_at = time.monotonic()
            await self.emit(input_audio_speech_stopped_event())
            if self.stt_live:
                self.stt_live.mark_vad_speech_ended()

        if self.stt_live:
            await self.stt_live.send_pcm16_16k(pcm16)
            return

        # Queue segmented transcription off the WS receive loop so audio frames never back up.
        if vad_res.speech_ended and vad_res.speech_audio:
            logger.info("[vozlab:vad] speech_ended call_id=%s bytes=%d", self.call_id or "web", len(vad_res.speech_audio))
            self._ensure_stt_worker()
            await self._stt_queue.put(vad_res.speech_audio)

    def _ensure_stt_worker(self) -> None:
        if self._stt_worker_task is None or self._stt_worker_task.done():
            self._stt_worker_task = asyncio.create_task(self._stt_worker_loop())

    async def _stt_worker_loop(self) -> None:
        try:
            while not self._closed:
                speech_audio = await self._stt_queue.get()
                if speech_audio is None or self._closed:
                    self._stt_queue.task_done()
                    break
                try:
                    await self._transcribe_and_dispatch(speech_audio)
                finally:
                    self._stt_queue.task_done()
        except asyncio.CancelledError:
            return

    async def _transcribe_and_dispatch(self, speech_audio: bytes) -> None:
        cfg = self.config_store.get_all()
        stt_cfg = cfg.get("stt", {})
        stt_provider = str(stt_cfg.get("provider", "deepgram")).strip().lower()
        text = ""
        stt_ms = 0

        if stt_provider in ("local", "faster-whisper", "whisper"):
            model_size = str(stt_cfg.get("model", "base"))
            logger.info("[vozlab:stt] starting local faster-whisper model=%s bytes=%d", model_size, len(speech_audio))
            try:
                text, stt_ms = await transcribe_segment_local(
                    pcm16_16k=speech_audio,
                    model_size=model_size,
                    language=self.language,
                )
            except Exception as exc:
                logger.exception("[vozlab:stt] local faster-whisper failed")
                if not self._closed:
                    await self._handle_pipeline_error(f"Error en STT local (Faster-Whisper): {type(exc).__name__}: {exc}")
                return
        else:
            openai_key = str(cfg.get("llm", {}).get("openai_api_key", "")).strip()
            if not openai_key and (self.llm_provider == "openai" and self.llm_api_key):
                openai_key = self.llm_api_key
            if not openai_key:
                await self._handle_pipeline_error("Falta Deepgram API Key, modo Local o OpenAI API Key para transcribir audio.")
                return
            try:
                text, stt_ms = await transcribe_segment_openai(
                    api_key=openai_key,
                    pcm16_16k=speech_audio,
                    language=self.language,
                )
            except Exception as exc:
                if not self._closed:
                    await self._handle_pipeline_error(f"Error en STT fallback: {type(exc).__name__}: {exc}")
                return

        logger.info("[vozlab:stt] finished provider=%s stt_ms=%d text=%r", stt_provider, stt_ms, text)
        if text and not self._closed:
            await self._handle_user_transcript(text, stt_ms)

    async def _handle_speech_started(self) -> None:
        if self.barge_in_enabled and self._is_bot_speaking:
            logger.info("[vozlab:barge_in] cancelling active spoken response")
            await self.cancel_active_response()
        await self.emit(input_audio_speech_started_event())

    async def _handle_user_transcript(self, text: str, stt_ms: int) -> None:
        clean = (text or "").strip()
        if not clean or self._closed:
            return
        self._last_stt_ms = stt_ms
        if self._last_speech_end_at is None:
            self._last_speech_end_at = time.monotonic()
        await self.emit(input_transcription_completed_event(clean))
        self.conversation.append_user(clean)
        self.start_response_task()

    async def add_tool_output(self, item: dict[str, Any]) -> None:
        call_id = str(item.get("call_id") or "")
        output = str(item.get("output") or "")
        tool_name = str(item.get("name") or self._tool_call_names.get(call_id) or "").strip()
        if call_id:
            self.conversation.append_tool_output(call_id=call_id, output=output, tool_name=tool_name)

    def start_response_task(self, override_instructions: str = "") -> None:
        # If multiple tools were issued in one batch and some outputs haven't arrived yet, wait for the remaining outputs
        # unless this is an explicit exact-phrase override (e.g. transfer greeting).
        if not override_instructions and self.conversation.has_pending_tools():
            logger.info(
                "[vozlab:turn] deferring response.create while waiting on pending tools=%s",
                sorted(self.conversation.pending_tool_ids()),
            )
            return
        if self._active_response_task and not self._active_response_task.done():
            self._active_response_task.cancel()
        self._active_response_task = asyncio.create_task(
            self._execute_response_turn(override_instructions=override_instructions)
        )

    async def cancel_active_response(self) -> None:
        if self._active_response_task and not self._active_response_task.done():
            self._active_response_task.cancel()
            try:
                await self._active_response_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    async def _execute_response_turn(self, override_instructions: str = "") -> None:
        async with self._turn_lock:
            if self._closed:
                return

            turn_started = time.monotonic()
            response_id = f"resp_{uuid.uuid4().hex[:12]}"
            item_id = f"item_{uuid.uuid4().hex[:12]}"
            await self.emit(response_created_event(response_id))

            cfg = self.config_store.get_all()
            tts_router = StreamingTtsRouter(cfg, requested_model=self.requested_model)
            self.active_tts_provider = tts_router.active_provider()
            tts_ttfb_ms = 0
            llm_ttft_ms = 0
            spoken_parts: list[str] = []

            try:
                exact_phrase = extract_exact_tts_phrase(override_instructions)
                if exact_phrase:
                    spoken_exact = clean_text_for_tts(exact_phrase) or exact_phrase
                    tts_ttfb_ms = await self._speak_phrase(
                        tts_router=tts_router,
                        phrase=spoken_exact,
                        response_id=response_id,
                        item_id=item_id,
                        turn_started=turn_started,
                        tts_ttfb_ms=tts_ttfb_ms,
                    )
                    spoken_parts.append(spoken_exact)
                    self.conversation.append_assistant_text(spoken_exact)
                else:
                    llm_router = self._resolve_llm_router(cfg)
                    sys_prompt = f"{self.instructions}\n\n{_VOICE_CALL_STYLE_HINT}"
                    if override_instructions:
                        sys_prompt = f"{sys_prompt}\n\n{override_instructions}"

                    messages: list[dict[str, Any]] = [
                        {"role": "system", "content": sys_prompt},
                        *self.conversation.build_window(max_messages=40),
                    ]

                    chunker = SentenceStreamBuffer(min_chars=12, max_chars=120)
                    tts_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

                    async def tts_worker() -> None:
                        nonlocal tts_ttfb_ms
                        while True:
                            phrase = await tts_queue.get()
                            if phrase is None:
                                tts_queue.task_done()
                                break
                            clean_phrase = clean_text_for_tts(phrase)
                            if not clean_phrase:
                                tts_queue.task_done()
                                continue
                            tts_ttfb_ms = await self._speak_phrase(
                                tts_router=tts_router,
                                phrase=clean_phrase,
                                response_id=response_id,
                                item_id=item_id,
                                turn_started=turn_started,
                                tts_ttfb_ms=tts_ttfb_ms,
                            )
                            spoken_parts.append(clean_phrase)
                            tts_queue.task_done()

                    worker_task = asyncio.create_task(tts_worker())

                    async def on_delta(delta: str) -> None:
                        for phrase in chunker.push(delta):
                            await tts_queue.put(phrase)

                    try:
                        llm_res = await llm_router.stream_turn(
                            messages=messages,
                            tools=self.tools,
                            on_text_delta=on_delta,
                        )
                        llm_ttft_ms = llm_res.ttft_ms
                        tail = chunker.flush()
                        if tail:
                            await tts_queue.put(tail)
                    finally:
                        await tts_queue.put(None)
                        await worker_task

                    if llm_res.tool_calls:
                        for tc in llm_res.tool_calls:
                            self._tool_call_names[tc.call_id] = tc.name
                        self.conversation.append_assistant_tool_calls(
                            content=clean_text_for_tts(llm_res.text) or None,
                            tool_calls=[
                                {
                                    "id": tc.call_id,
                                    "type": "function",
                                    "function": {"name": tc.name, "arguments": tc.arguments},
                                }
                                for tc in llm_res.tool_calls
                            ],
                        )
                        for tc in llm_res.tool_calls:
                            await self.emit(
                                function_call_arguments_done_event(
                                    call_id=tc.call_id,
                                    name=tc.name,
                                    arguments=tc.arguments,
                                )
                            )
                    elif llm_res.text:
                        self.conversation.append_assistant_text(llm_res.text)

                final_transcript = " ".join(spoken_parts).strip()
                if final_transcript:
                    await self.emit(response_audio_transcript_done_event(final_transcript, response_id, item_id))
                    await self.emit(response_audio_done_event(response_id, item_id))
                await self.emit(response_done_event(response_id))

                total_ms = max(1, int((time.monotonic() - (self._last_speech_end_at or turn_started)) * 1000))
                self._last_speech_end_at = None
                turn_chars = len(final_transcript)
                self.total_tts_chars += turn_chars
                self.request_store.record(
                    request_type="voice_turn",
                    status="ok",
                    tenant=self.tenant,
                    agent_id=self.agent_id,
                    call_id=self.call_id,
                    model=f"{self.llm_provider}:{self.llm_model}",
                    voice=self.voice,
                    speed=self.speed,
                    stt_ms=self._last_stt_ms,
                    llm_ms=llm_ttft_ms,
                    tts_ms=tts_ttfb_ms,
                    total_ms=total_ms,
                    summary=final_transcript[:160] or "Tool call turno ejecutado",
                )
                if self.platform_store is not None:
                    self.platform_store.record_usage(
                        event_type="voice_turn",
                        status="ok",
                        api_key_id=self.api_key["id"] if self.api_key else None,
                        api_key_name=self.api_key["name"] if self.api_key else ("playground_web" if self.is_web_demo else ""),
                        profile_id=self.requested_model,
                        tts_provider=self.active_tts_provider,
                        voice=self.voice,
                        llm_model=f"{self.llm_provider}:{self.llm_model}",
                        tenant=self.tenant,
                        agent_id=self.agent_id,
                        call_id=self.call_id,
                        tts_chars=turn_chars,
                        stt_ms=self._last_stt_ms,
                        llm_ms=llm_ttft_ms,
                        tts_ms=tts_ttfb_ms,
                        total_ms=total_ms,
                        summary=final_transcript[:160] or "Tool call turno ejecutado",
                        client_ip=self.client_ip,
                        billable=False,
                    )
                logger.info(
                    "[vozlab:turn] ok stt_ms=%d llm_ms=%d tts_ms=%d total_ms=%d text=%r",
                    self._last_stt_ms,
                    llm_ttft_ms,
                    tts_ttfb_ms,
                    total_ms,
                    final_transcript[:120],
                )
            except asyncio.CancelledError:
                logger.info("[vozlab:turn] cancelled")
                raise
            except Exception as exc:
                logger.exception("[vozlab:turn] error during response generation")
                await self._handle_pipeline_error(f"{type(exc).__name__}: {exc}")
            finally:
                self._is_bot_speaking = False

    async def _speak_phrase(
        self,
        *,
        tts_router: StreamingTtsRouter,
        phrase: str,
        response_id: str,
        item_id: str,
        turn_started: float,
        tts_ttfb_ms: int,
    ) -> int:
        phrase_started = time.monotonic()
        first_chunk_ms = tts_ttfb_ms
        self._is_bot_speaking = True
        async for pcm_chunk in tts_router.stream_pcm24k(text=phrase, voice=self.voice, speed=self.speed):
            if first_chunk_ms == 0:
                first_chunk_ms = max(1, int((time.monotonic() - phrase_started) * 1000))
            await self.emit(
                response_audio_delta_event(
                    pcm24_bytes=pcm_chunk,
                    response_id=response_id,
                    item_id=item_id,
                )
            )
        return first_chunk_ms

    async def _handle_pipeline_error(self, message: str) -> None:
        self.request_store.record(
            request_type="voice_turn",
            status="error",
            tenant=self.tenant,
            agent_id=self.agent_id,
            call_id=self.call_id,
            model=f"{self.llm_provider}:{self.llm_model}",
            voice=self.voice,
            speed=self.speed,
            error=message,
        )
        if self.platform_store is not None:
            self.platform_store.record_usage(
                event_type="voice_turn",
                status="error",
                api_key_id=self.api_key["id"] if self.api_key else None,
                api_key_name=self.api_key["name"] if self.api_key else ("playground_web" if self.is_web_demo else ""),
                profile_id=self.requested_model,
                tts_provider=self.active_tts_provider,
                voice=self.voice,
                llm_model=f"{self.llm_provider}:{self.llm_model}",
                tenant=self.tenant,
                agent_id=self.agent_id,
                call_id=self.call_id,
                error=message,
                client_ip=self.client_ip,
                billable=False,
            )
        await self.emit(error_event(message))

    async def close(self) -> None:
        self._closed = True
        if self._stt_worker_task and not self._stt_worker_task.done():
            self._stt_worker_task.cancel()
            try:
                await self._stt_worker_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        await self.cancel_active_response()
        if self.stt_live:
            await self.stt_live.close()
            self.stt_live = None
